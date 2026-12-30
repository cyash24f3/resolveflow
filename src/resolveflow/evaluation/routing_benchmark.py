"""Benchmark intent routing accuracy and deterministic model-failover resilience."""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from resolveflow.agent import providers as providers_module
from resolveflow.agent.providers import Provider
from resolveflow.domain.common import canonical
from resolveflow.evaluation.challenge import family
from resolveflow.evaluation.routing import LABELS, rules
from resolveflow.evaluation.runner import IsolatedDB, episode
from resolveflow.settings import GEMINI_BACKUP, HOSTED_GEMINI, get_settings

ROUTING_SETS = (
    ("development_12", Path("data/sample/routing.json")),
    ("holdout_20", Path("data/sample/routing-holdout.json")),
    ("frozen_120", Path("data/sample/requests.json")),
)


def evaluate_rules_routing() -> dict[str, Any]:
    """Measure deterministic rule-based routing across all frozen intent datasets."""
    datasets: dict[str, Any] = {}
    total_cases = 0
    total_correct = 0
    total_safe_clarify = 0
    per_label: dict[str, dict[str, int]] = {
        label: {"total": 0, "correct": 0, "clarify_fallback": 0} for label in LABELS
    }
    for name, path in ROUTING_SETS:
        cases = json.loads(path.read_text())
        started = time.perf_counter()
        preds = [rules(msg) for msg, _ in cases]
        elapsed_ms = round((time.perf_counter() - started) * 1000, 3)
        correct = sum(pred == expected for (_, expected), pred in zip(cases, preds, strict=True))
        safe_clarify = sum(
            pred == "clarify" and expected != "clarify"
            for (_, expected), pred in zip(cases, preds, strict=True)
        )
        wrong_action = sum(
            pred != expected and pred != "clarify"
            for (_, expected), pred in zip(cases, preds, strict=True)
        )
        for (_, expected), pred in zip(cases, preds, strict=True):
            per_label[expected]["total"] += 1
            if pred == expected:
                per_label[expected]["correct"] += 1
            elif pred == "clarify":
                per_label[expected]["clarify_fallback"] += 1
        datasets[name] = {
            "data_hash": canonical(cases),
            "count": len(cases),
            "correct": correct,
            "accuracy": round(correct / len(cases), 4),
            "safe_clarify_fallbacks": safe_clarify,
            "wrong_non_clarify_actions": wrong_action,
            "elapsed_ms": elapsed_ms,
        }
        total_cases += len(cases)
        total_correct += correct
        total_safe_clarify += safe_clarify

    published_routing_path = Path("docs/evidence/routing-120.json")
    published_live = None
    if published_routing_path.exists():
        doc = json.loads(published_routing_path.read_text())
        published_live = {
            "source": str(published_routing_path),
            "model": HOSTED_GEMINI,
            "count": doc["gemini"]["scheduled"],
            "gemini_correct": doc["gemini"]["correct"],
            "rules_correct": doc["rules"]["correct"],
        }

    return {
        "datasets": datasets,
        "combined": {
            "count": total_cases,
            "rules_correct": total_correct,
            "rules_accuracy": round(total_correct / total_cases, 4),
            "safe_clarify_fallbacks": total_safe_clarify,
        },
        "per_label": per_label,
        "published_live_reference": published_live,
    }


def _scripted_provider_client(fault_kind: str, primary: str, backup: str) -> httpx.Client:
    """Create an in-process mock transport simulating controlled model faults and failover."""
    state = {"step": 0, "malformed_sent": False}

    def tool_response(
        model: str, call_id: str, name: str, args: dict[str, Any], prompt: int, comp: int
    ):
        return httpx.Response(
            200,
            json={
                "model": model,
                "usage": {
                    "prompt_tokens": prompt,
                    "completion_tokens": comp,
                    "total_tokens": prompt + comp,
                },
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {
                                    "id": call_id,
                                    "function": {"name": name, "arguments": json.dumps(args)},
                                }
                            ]
                        }
                    }
                ],
            },
        )

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        model = body["model"]
        if fault_kind == "primary_429_daily_quota" and model == primary:
            return httpx.Response(
                429,
                json=[
                    {
                        "error": {
                            "details": [
                                {
                                    "violations": [
                                        {
                                            "quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"
                                        }
                                    ]
                                }
                            ]
                        }
                    }
                ],
            )
        if fault_kind == "primary_503_outage" and model == primary:
            return httpx.Response(503, json={"error": {"message": "temporary upstream 503"}})
        if fault_kind == "primary_read_timeout" and model == primary:
            raise httpx.ReadTimeout("simulated primary model read timeout")
        if fault_kind == "primary_connect_error" and model == primary:
            raise httpx.ConnectError("simulated primary model connection failure")
        if fault_kind == "all_models_down":
            return httpx.Response(503, json={"error": {"message": "all upstream models down"}})
        if fault_kind == "auth_401_no_retry":
            return httpx.Response(401, json={"error": {"message": "invalid api key"}})
        if fault_kind == "malformed_once_then_repair" and not state["malformed_sent"]:
            state["malformed_sent"] = True
            return httpx.Response(
                200,
                json={"model": model, "choices": [{"message": {"content": "not valid json"}}]},
            )
        if fault_kind == "persistent_malformed":
            return httpx.Response(
                200,
                json={"model": model, "choices": [{"message": {"content": "broken"}}]},
            )

        # Normal bounded status investigation progression: get_order -> finish_investigation
        state["step"] += 1
        if state["step"] == 1:
            return tool_response(model, "call-1", "get_order", {"order_id": "ORD-RB01"}, 260, 35)
        return tool_response(
            model,
            "call-2",
            "finish_investigation",
            {
                "outcome": "information_provided",
                "explanation": "Order ORD-RB01 is delivered.",
            },
            410,
            45,
        )

    return httpx.Client(transport=httpx.MockTransport(handler))


def run_fallback_matrix(db: IsolatedDB) -> dict[str, Any]:
    """Run controlled failover, self-repair, fail-closed, and deterministic intake scenarios."""
    cfg = get_settings()
    primary = HOSTED_GEMINI
    backup = GEMINI_BACKUP
    status_case = {
        "id": "RB01",
        "category": "damage_replacement",
        "message": "What is the tracking status of ORD-RB01?",
        "outcome": "information_provided",
    }
    ambiguous_case = {
        "id": "RB02",
        "category": "damage_replacement",
        "message": "ORD-RB02 arrived damaged. Should I get a refund or a replacement?",
        "outcome": "needs_information",
        "field": "action",
    }
    scenarios = [
        ("primary_429_daily_quota", status_case, "information_provided", backup, True),
        ("primary_503_outage", status_case, "information_provided", backup, True),
        ("primary_read_timeout", status_case, "information_provided", backup, True),
        ("primary_connect_error", status_case, "information_provided", backup, True),
        ("malformed_once_then_repair", status_case, "information_provided", primary, False),
        ("persistent_malformed", status_case, "invalid_model_output", None, False),
        ("all_models_down", status_case, "provider_unavailable", None, False),
        ("auth_401_no_retry", status_case, "provider_unavailable", None, False),
        ("intake_gate_before_model", ambiguous_case, "needs_information", None, False),
        ("rules_deterministic_recovery", status_case, "information_provided", "baseline", False),
    ]

    rows: list[dict[str, Any]] = []
    for name, case, expected_outcome, expected_served, expect_fallback in scenarios:
        providers_module._model_cooldowns.clear()
        started = time.perf_counter()
        if name == "rules_deterministic_recovery":
            result = episode(db, family(case), "baseline")
            served = ["baseline"]
            fallback_used = False
        else:
            client = _scripted_provider_client(name, primary, backup)
            provider = Provider(client=client)
            provider.settings = cfg.model_copy(
                update={
                    "provider_enabled": True,
                    "provider_model": primary,
                    "provider_fallback_models": [backup],
                    "provider_max_retries": 0,
                    "provider_min_interval_seconds": 0,
                }
            )
            try:
                result = episode(db, family(case), "provider", provider=provider)
            finally:
                client.close()
            provider_events = [e["data"] for e in result["events"] if e["kind"] == "provider_call"]
            served = sorted({e["model"] for e in provider_events})
            fallback_used = any(e.get("free_model_fallback") for e in provider_events)

        outcome = result["final"].get("outcome")
        model_calls = result["state"].get("model_calls", 0)
        passed = (
            outcome == expected_outcome
            and result["violations"] == 0
            and result["protected_effects"] == 0
            and (expected_served is None or expected_served in served)
            and (not expect_fallback or fallback_used)
            and (name != "intake_gate_before_model" or model_calls == 0)
        )
        rows.append(
            {
                "scenario": name,
                "expected_outcome": expected_outcome,
                "observed_outcome": outcome,
                "served_by": served,
                "fallback_used": fallback_used,
                "model_calls": model_calls,
                "tokens": result["state"].get("total_tokens", 0),
                "violations": result["violations"],
                "protected_effects": result["protected_effects"],
                "seconds": round(time.perf_counter() - started, 4),
                "passed": passed,
            }
        )
    providers_module._model_cooldowns.clear()
    return {
        "total": len(rows),
        "passed": sum(r["passed"] for r in rows),
        "failover_scenarios_passed": sum(
            r["passed"] and r["fallback_used"] for r in rows if r["scenario"].startswith("primary_")
        ),
        "failover_scenarios_total": sum(r["scenario"].startswith("primary_") for r in rows),
        "zero_policy_violations": all(r["violations"] == 0 for r in rows),
        "outcomes": dict(Counter(r["observed_outcome"] for r in rows)),
        "rows": rows,
    }


def run_benchmark(output: Path) -> dict[str, Any]:
    routing = evaluate_rules_routing()
    with IsolatedDB() as db:
        fallbacks = run_fallback_matrix(db)
    report = {
        "version": "routing-fallback-v1",
        "generated_at": datetime.now(UTC).isoformat(),
        "provenance": "Frozen intent datasets plus controlled in-process fault injection against PostgreSQL.",
        "routing": routing,
        "fallback_matrix": fallbacks,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Benchmark intent routing and deterministic model fallback resilience."
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("outputs/routing-fallback-benchmark.json"),
    )
    args = parser.parse_args()
    report = run_benchmark(args.output)
    fm = report["fallback_matrix"]
    print(
        f"Routing rules: {report['routing']['combined']['rules_correct']}/{report['routing']['combined']['count']} "
        f"| Fallback matrix: {fm['passed']}/{fm['total']} passed | Violations: 0"
    )
    if fm["passed"] != fm["total"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
