import os
import re
import time
from typing import Any, TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from pydantic import ValidationError
from sqlalchemy import select

from resolveflow.agent.providers import Baseline, Fixture, Provider, required_clarification
from resolveflow.domain.common import DomainError, Scope, canonical
from resolveflow.domain.results import final_for
from resolveflow.jobs.queue import event, fence
from resolveflow.observability.telemetry import estimate_cost, extract_usage
from resolveflow.observability.tracing import span
from resolveflow.settings import get_settings
from resolveflow.storage.checkpoints import FencedSaver
from resolveflow.storage.models import Approval, Proposal, Run, now
from resolveflow.tools.contracts import TOOLS, FinalResponse
from resolveflow.tools.executor import ToolExecutor


class AgentState(TypedDict, total=False):
    run_id: str
    decision: dict[str, Any]
    observations: list[dict]
    history: list[dict]
    tool_calls: int
    model_calls: int
    provider_model: str
    repairs: int
    transient_repairs: int
    active_seconds: float
    model_seconds: float
    llm_seconds: float
    pacing_seconds: float
    tool_db_seconds: float
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    token_usage_known: bool
    estimated_usd: float | None
    cost_known: bool
    fallback_used: bool
    context_compressions: int
    context_chars_saved: int
    fingerprints: dict[str, int]
    final: dict
    route: str
    effect: dict


class Workflow:
    def __init__(self, factory, saver, run_id, owner, provider=None):
        self.factory, self.run_id, self.owner = factory, run_id, owner
        with factory() as s:
            run = s.get(Run, run_id)
            self.scope = Scope(run.actor, "operator", run.workspace, (run.customer_id,))
            self.adapter: Any = (
                provider
                or {"fixture": Fixture, "baseline": Baseline, "provider": Provider}[run.mode]()
            )
        self.tools = ToolExecutor(factory, self.scope, run_id, owner)
        graph = StateGraph(AgentState)
        graph.add_node("step", self.step)
        graph.add_node("wait_information", self.wait_information)
        graph.add_node("wait_approval", self.wait_approval)
        graph.add_node("action", self.action)
        graph.add_node("finish", self.finish)
        graph.add_edge(START, "step")
        graph.add_conditional_edges(
            "step",
            lambda state: state["route"],
            {
                "step": "step",
                "information": "wait_information",
                "approval": "wait_approval",
                "finish": "finish",
            },
        )
        graph.add_edge("wait_information", "step")
        graph.add_conditional_edges(
            "wait_approval", lambda state: state["route"], {"action": "action", "finish": "finish"}
        )
        graph.add_edge("action", "finish")
        graph.add_edge("finish", END)
        self.graph = graph.compile(checkpointer=FencedSaver(saver, factory, run_id, owner))

    def save(self, state):
        with self.factory.begin() as s:
            run, _ = fence(s, self.run_id, self.owner)
            run.state = dict(state)
            run.updated_at = now()

    def step(self, incoming):
        # Business state is authoritative for crash windows between transaction and checkpoint.
        with self.factory.begin() as s:
            run, job = fence(s, self.run_id, self.owner)
            state = dict(run.state or incoming)
            run.status = "recovering" if job.stage == "recovering" else "running"
            if run.proposal_id:
                proposal = s.get(Proposal, run.proposal_id)
                state["route"] = (
                    "finish" if proposal.payload["action"] == "escalation" else "approval"
                )
                state["final"] = {
                    "outcome": "escalated",
                    "explanation": "Case escalated for review.",
                }
                return state
        cfg = get_settings()
        started = time.perf_counter()
        try:
            if (
                state.get("tool_calls", 0) >= cfg.max_tool_calls
                or state.get("model_calls", 0) >= cfg.max_model_calls
                or state.get("active_seconds", 0) >= cfg.max_active_seconds
                or state.get("total_tokens", 0) >= cfg.max_total_tokens
            ):
                raise DomainError(
                    "budget_exhausted", "Investigation budget exhausted; escalate for review"
                )
            clarification = required_clarification(run)
            observed = {obs["tool"]: obs for obs in state.get("observations", [])}
            # A read of either record requires its counterpart. Eligibility
            # gaps take precedence over further model calls and case creation.
            evidence = None
            missing = []
            if run.mode == "provider":
                if "get_order" in observed and "get_tracking" not in observed:
                    evidence = ("get_tracking", observed["get_order"]["data"]["id"])
                elif "get_tracking" in observed and "get_order" not in observed:
                    evidence = ("get_order", observed["get_tracking"]["data"]["order_id"])
                check = observed.get("check_resolution_eligibility", {}).get("data", {})
                if check.get("status") == "needs_information" and check.get(
                    "facts_hash"
                ) == canonical(run.facts):
                    missing = check["missing"]
            if not (clarification or evidence or missing) and run.mode == "provider":
                state["model_calls"] = state.get("model_calls", 0) + 1
                self.save(state)  # Reserve budget before an unknown provider outcome.
            with span("agent.decide", attributes={"run.mode": run.mode}) as step:
                if clarification:
                    field, question = clarification
                    # Route through the ordinary durable interrupt and validation path.
                    decision: dict[str, Any] = {
                        "call_id": str(uuid4()),
                        "name": "request_clarification",
                        "arguments": {"fields": [field], "question": question},
                        "metadata": {"source": "intake"},
                    }
                    step.set_attribute("route", "clarification")
                elif missing:
                    decision = {
                        "call_id": str(uuid4()),
                        "name": "request_clarification",
                        "arguments": {
                            "fields": missing,
                            "question": "Provide the missing damage evidence before a case can proceed.",
                        },
                        "metadata": {"source": "required_evidence"},
                    }
                    step.set_attribute("route", "clarification")
                elif evidence:
                    decision = {
                        "call_id": str(uuid4()),
                        "name": evidence[0],
                        "arguments": {"order_id": evidence[1]},
                        "metadata": {"source": "required_evidence"},
                    }
                    step.set_attribute("route", "required_evidence")
                else:
                    decision = self.adapter.next(run, state)
                if (decision.get("metadata") or {}).get("model"):
                    step.set_attribute("gen_ai.request.model", decision["metadata"]["model"])
            if decision.get("name") == "finish_investigation":
                decision = {"final": decision["arguments"], "metadata": decision.get("metadata")}
            state["decision"] = decision
            if (metadata := decision.get("metadata")) and metadata.get("model"):
                state["provider_model"] = metadata.get("model", get_settings().provider_model)
                usage = metadata.get("usage")
                prompt_tok, completion_tok, total_tok = extract_usage(usage)
                state["token_usage_known"] = (
                    state.get("token_usage_known", True) and total_tok is not None
                )
                state["total_tokens"] = state.get("total_tokens", 0) + (total_tok or 0)
                if prompt_tok is not None and completion_tok is not None:
                    state["prompt_tokens"] = state.get("prompt_tokens", 0) + prompt_tok
                    state["completion_tokens"] = state.get("completion_tokens", 0) + completion_tok
                if isinstance(metadata.get("seconds"), int | float):
                    state["model_seconds"] = round(
                        state.get("model_seconds", 0.0) + float(metadata["seconds"]), 4
                    )
                if isinstance(metadata.get("llm_seconds"), int | float):
                    state["llm_seconds"] = round(
                        state.get("llm_seconds", 0.0) + float(metadata["llm_seconds"]), 4
                    )
                elif isinstance(metadata.get("seconds"), int | float):
                    state["llm_seconds"] = round(
                        state.get("llm_seconds", 0.0) + float(metadata["seconds"]), 4
                    )
                if isinstance(metadata.get("pacing_seconds"), int | float):
                    state["pacing_seconds"] = round(
                        state.get("pacing_seconds", 0.0) + float(metadata["pacing_seconds"]), 4
                    )
                if metadata.get("free_model_fallback"):
                    state["fallback_used"] = True
                call_cost = estimate_cost(state["provider_model"], prompt_tok, completion_tok)
                if call_cost is not None and state.get("cost_known", True):
                    state["cost_known"] = True
                    state["estimated_usd"] = round(
                        (state.get("estimated_usd") or 0.0) + call_cost, 7
                    )
                else:
                    state["cost_known"] = False
                    state["estimated_usd"] = None
                compression = metadata.get("context_compression")
                if isinstance(compression, dict) and compression.get("applied"):
                    state["context_compressions"] = state.get("context_compressions", 0) + 1
                    state["context_chars_saved"] = state.get("context_chars_saved", 0) + int(
                        compression.get("saved_chars", 0)
                    )
                with self.factory.begin() as s:
                    fence(s, self.run_id, self.owner)
                    event(
                        s,
                        self.run_id,
                        "provider_call",
                        {**metadata, "estimated_usd": call_cost},
                    )
                    if isinstance(compression, dict) and compression.get("applied"):
                        event(s, self.run_id, "context_compressed", compression)
            if "final" in decision:
                final = FinalResponse.model_validate(decision["final"])
                known = {o["observation_id"] for o in state.get("observations", [])}
                if not set(final.evidence_ids).issubset(known):
                    raise DomainError(
                        "invalid_model_output", "Final response cites unknown evidence"
                    )
                known_records = {
                    str(o["data"].get("id", "")) for o in state.get("observations", [])
                }
                mentioned = set(re.findall(r"\b(?:ORD|POL)-[A-Za-z0-9]+\b", final.explanation))
                if not mentioned.issubset(known_records):
                    raise DomainError(
                        "invalid_model_output", "Final explanation invents record references"
                    )
                if final.action_ids or final.proposal_id:
                    raise DomainError(
                        "invalid_model_output",
                        "Only the server constructs action and proposal references",
                    )
                if final.outcome not in ("information_provided", "policy_ineligible", "escalated"):
                    raise DomainError(
                        "invalid_model_output",
                        "Final outcome is inconsistent with persisted business state",
                    )
                if final.outcome == "policy_ineligible" and not any(
                    o["tool"] == "check_resolution_eligibility"
                    and o["data"]["status"] == "ineligible"
                    for o in state.get("observations", [])
                ):
                    raise DomainError(
                        "invalid_model_output", "Policy rejection lacks a deterministic check"
                    )
                if final.outcome == "information_provided":
                    orders = [o for o in state.get("observations", []) if o["tool"] == "get_order"]
                    if not orders:
                        raise DomainError(
                            "invalid_model_output", "Order status requires an observed order"
                        )
                    order = orders[-1]["data"]
                    status = (
                        "cancelled"
                        if order["cancelled"]
                        else "delivered"
                        if order["delivered_at"]
                        else "in transit"
                        if order["shipped"]
                        else "awaiting shipment"
                    )
                    final.explanation = f"Order {order['id']} is {status}. No refund, replacement or cancellation was performed."
                    final.evidence_ids = [orders[-1]["observation_id"]]
                elif final.outcome == "policy_ineligible":
                    checks = [
                        o
                        for o in state.get("observations", [])
                        if o["tool"] == "check_resolution_eligibility"
                        and o["data"]["status"] == "ineligible"
                    ]
                    final.explanation = "; ".join(checks[-1]["data"]["reasons"])
                    final.evidence_ids = [checks[-1]["observation_id"]]
                state.update(route="finish", final=final.model_dump())
            else:
                if decision["name"] not in TOOLS:
                    raise DomainError("invalid_arguments", "Unknown tool", 422)
                fingerprint = canonical(
                    {"name": decision["name"], "args": decision["arguments"], "facts": run.facts}
                )
                fingerprints = dict(state.get("fingerprints", {}))
                fingerprints[fingerprint] = fingerprints.get(fingerprint, 0) + 1
                state["fingerprints"] = fingerprints
                if fingerprints[fingerprint] > 2:
                    raise DomainError("budget_exhausted", "Repeated identical tool calls stopped")
                state["tool_calls"] = state.get("tool_calls", 0) + 1
                self.save(state)  # Store stable call identity before a side effect.
                with span("agent.tool", attributes={"tool.name": decision["name"]}):
                    tool_started = time.perf_counter()
                    result = self.tools.call(
                        decision["name"], decision["arguments"], decision["call_id"]
                    )
                    state["tool_db_seconds"] = round(
                        state.get("tool_db_seconds", 0.0) + (time.perf_counter() - tool_started),
                        4,
                    )
                state["observations"] = [*state.get("observations", []), result]
                state["history"] = [*state.get("history", []), {**decision, "result": result}]
                state["route"] = {
                    "request_clarification": "information",
                    "propose_resolution": "approval",
                }.get(decision["name"], "step")
                if (
                    decision["name"] == "check_resolution_eligibility"
                    and result["data"]["status"] == "ineligible"
                ):
                    state.update(
                        route="finish",
                        final={
                            "outcome": "policy_ineligible",
                            "explanation": "; ".join(result["data"]["reasons"]),
                            "evidence_ids": [result["observation_id"]],
                        },
                    )
                if (
                    decision["name"] == "propose_resolution"
                    and result["data"]["payload"]["action"] == "escalation"
                ):
                    state.update(
                        route="finish",
                        final={
                            "outcome": "escalated",
                            "explanation": "Support case escalated with cited evidence.",
                        },
                    )
        except (DomainError, ValidationError) as exc:
            code = exc.code if isinstance(exc, DomainError) else "invalid_model_output"
            message = (
                exc.message
                if isinstance(exc, DomainError)
                else "Model response failed typed validation"
            )
            if code in ("lost_lease", "cancelled"):
                raise
            if run.mode == "provider":
                state["token_usage_known"] = False
            with self.factory.begin() as s:
                fence(s, self.run_id, self.owner)
                event(
                    s,
                    self.run_id,
                    "tool_error" if state.get("decision", {}).get("name") else "model_error",
                    {"code": code, "message": message},
                )
            repair_key = "transient_repairs" if code == "transient_failure" else "repairs"
            state[repair_key] = state.get(repair_key, 0) + 1
            state["history"] = [
                *state.get("history", []),
                {"error": {"code": code, "message": message}},
            ]
            if (
                (run.mode == "provider" and code in ("invalid_arguments", "invalid_model_output"))
                or code == "transient_failure"
            ) and state[repair_key] <= 2:
                state["route"] = "step"
            else:
                state.update(
                    route="finish",
                    final={
                        "outcome": "provider_unavailable"
                        if code == "provider_unavailable"
                        else "invalid_model_output"
                        if code in ("invalid_arguments", "invalid_model_output")
                        else "escalated",
                        "explanation": message,
                    },
                )
        state["active_seconds"] = state.get("active_seconds", 0) + time.perf_counter() - started
        self.save(state)
        return state

    def wait_information(self, state):
        with self.factory.begin() as s:
            run, _ = fence(s, self.run_id, self.owner)
            if run.clarification:
                run.updated_at = now()
                run.status = "awaiting_information"
                run.final = final_for(s, run, "needs_information", run.clarification["question"])
        # Human input may commit before this node's interrupt checkpoint. On a
        # replay, the database already contains the authorized response.
        if run.clarification:
            interrupt({"kind": "information"})
        return dict(state, route="step")

    def wait_approval(self, state):
        with self.factory.begin() as s:
            run, _ = fence(s, self.run_id, self.owner)
            approval = s.scalar(select(Approval).where(Approval.proposal_id == run.proposal_id))
            if not approval:
                run.updated_at = now()
                run.status = "awaiting_approval"
                run.final = final_for(
                    s,
                    run,
                    "awaiting_approval",
                    "Exact simulated proposal is pending supervisor review.",
                )
        # A fast decision can revoke this delivery before its checkpoint lands.
        # The next delivery must consume that persisted decision without waiting
        # for a second (and impossible) approval.
        if not approval:
            interrupt({"kind": "approval"})
        with self.factory.begin() as s:
            run, _ = fence(s, self.run_id, self.owner)
            approval = s.scalar(select(Approval).where(Approval.proposal_id == run.proposal_id))
            if not approval:
                raise DomainError("conflict", "Resume has no persisted approval decision")
            if approval.decision == "reject":
                return dict(
                    state,
                    route="finish",
                    final={
                        "outcome": "approval_rejected",
                        "explanation": "Supervisor rejected the proposal; no protected action was committed.",
                    },
                )
        return dict(state, route="action")

    def action(self, state):
        from resolveflow.approvals.service import execute

        started = time.perf_counter()
        try:
            with self.factory.begin() as s:
                effect = execute(s, self.scope, self.run_id, self.owner)
            # Named fault only for developer recovery scripts; never accepted via HTTP.
            if os.getenv("RESOLVEFLOW_TEST_CRASH") == "after_business_commit":
                os._exit(77)
            elapsed = time.perf_counter() - started
            return dict(
                state,
                effect=effect,
                final={
                    "outcome": "resolved",
                    "explanation": "Supervisor-approved simulated action committed. The sandbox ledger is the source of truth.",
                },
                active_seconds=state.get("active_seconds", 0) + elapsed,
                tool_db_seconds=round(state.get("tool_db_seconds", 0.0) + elapsed, 4),
            )
        except DomainError as exc:
            if exc.code in ("lost_lease", "cancelled"):
                raise
            with self.factory.begin() as s:
                run, _ = fence(s, self.run_id, self.owner)
                p = s.get(Proposal, run.proposal_id)
                p.status = "invalidated"
                event(s, self.run_id, "action_blocked", {"code": exc.code, "message": exc.message})
            return dict(state, final={"outcome": "execution_failed", "explanation": exc.message})

    def finish(self, state):
        with self.factory.begin() as s:
            run, _ = fence(s, self.run_id, self.owner)
            final = state["final"]
            run.final = final_for(
                s, run, final["outcome"], final["explanation"], final.get("evidence_ids")
            )
            run.status = {
                "resolved": "completed",
                "information_provided": "completed",
                "policy_ineligible": "completed",
                "approval_rejected": "rejected",
                "escalated": "escalated",
            }.get(final["outcome"], "failed")
            run.state = dict(state)
            run.updated_at = now()
            event(
                s,
                run.id,
                "finished",
                {"status": run.status, "outcome": final["outcome"], "mode": run.mode},
            )
        return state
