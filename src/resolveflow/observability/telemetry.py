"""Per-request token, cost, and latency telemetry aggregation."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from sqlalchemy import select

from resolveflow.settings import get_settings
from resolveflow.storage.models import Event, Run


def extract_usage(usage: dict[str, Any] | None) -> tuple[int | None, int | None, int | None]:
    """Return (prompt_tokens, completion_tokens, total_tokens) or Nones if absent."""
    if not isinstance(usage, dict):
        return None, None, None
    total = usage.get("total_tokens")
    if type(total) is not int or total < 0:
        return None, None, None
    prompt = usage.get("prompt_tokens")
    completion = usage.get("completion_tokens")
    if type(prompt) is int and prompt >= 0:
        if type(completion) is not int or completion < 0:
            completion = max(0, total - prompt)
        return prompt, completion, total
    return None, None, total


def estimate_cost(
    model: str | None,
    prompt_tokens: int | None,
    completion_tokens: int | None,
    pricing: dict[str, list[float]] | None = None,
) -> float | None:
    """Compute USD cost only when both token split and explicit model pricing are available."""
    if not model or prompt_tokens is None or completion_tokens is None:
        return None
    table = pricing if pricing is not None else get_settings().model_pricing
    rates = table.get(model)
    if not rates or len(rates) != 2:
        return None
    return round((prompt_tokens * rates[0] + completion_tokens * rates[1]) / 1_000_000, 7)


def _percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[round((len(ordered) - 1) * p)], 4)


def run_timing_summary(run: Run, pricing: dict[str, list[float]] | None = None) -> dict[str, Any]:
    """Build per-run timing, token, cost, and compression fields for API responses."""
    state = run.state or {}
    known = bool(state.get("token_usage_known")) and state.get("model_calls", 0) > 0
    prompt = state.get("prompt_tokens") if known else None
    completion = state.get("completion_tokens") if known else None
    total = state.get("total_tokens") if known else None
    cost = state.get("estimated_usd")
    if cost is None and known:
        cost = estimate_cost(state.get("provider_model"), prompt, completion, pricing=pricing)
    return {
        "active_seconds": state.get("active_seconds"),
        "model_seconds": state.get("model_seconds", 0.0),
        "llm_seconds": state.get("llm_seconds", 0.0),
        "pacing_seconds": state.get("pacing_seconds", 0.0),
        "tool_db_seconds": state.get("tool_db_seconds", 0.0),
        "tool_calls": state.get("tool_calls", 0),
        "model_calls": state.get("model_calls", 0),
        "model": state.get("provider_model"),
        "fallback_used": bool(state.get("fallback_used", False)),
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "tokens": total,
        "estimated_usd": cost,
        "context_compressions": state.get("context_compressions", 0),
        "context_chars_saved": state.get("context_chars_saved", 0),
    }


def telemetry_dashboard(
    s,
    ids,
    limit: int = 50,
    mode: str | None = None,
    pricing: dict[str, list[float]] | None = None,
) -> dict[str, Any]:
    """Aggregate per-request and per-model token, cost, and latency metrics."""
    query = select(Run).where(Run.id.in_(ids))
    if mode:
        query = query.where(Run.mode == mode)
    runs = list(s.scalars(query.order_by(Run.created_at.desc()).limit(limit)))
    run_ids = [r.id for r in runs]
    events_by_run: dict[str, list[Event]] = defaultdict(list)
    if run_ids:
        for ev in s.scalars(
            select(Event)
            .where(
                Event.run_id.in_(run_ids),
                Event.kind.in_(
                    ("provider_call", "job_started", "job_finished", "context_compressed")
                ),
            )
            .order_by(Event.id)
        ):
            events_by_run[ev.run_id].append(ev)

    table = pricing if pricing is not None else get_settings().model_pricing
    per_model: dict[str, dict[str, Any]] = {}
    items: list[dict[str, Any]] = []

    active_latencies: list[float] = []
    model_latencies: list[float] = []
    llm_latencies: list[float] = []
    pacing_latencies: list[float] = []
    tool_db_latencies: list[float] = []
    queue_latencies: list[float] = []
    total_llm_seconds = 0.0
    total_pacing_seconds = 0.0
    total_tool_db_seconds = 0.0
    total_prompt = 0
    total_completion = 0
    total_tokens = 0
    token_known_runs = 0
    provider_runs = 0
    total_cost = 0.0
    priced_calls = 0
    unpriced_calls = 0
    total_model_calls = 0
    total_tool_calls = 0
    total_fallback_calls = 0
    total_compressions = 0
    total_chars_saved = 0

    for run in runs:
        state = run.state or {}
        evs = events_by_run.get(run.id, [])
        provider_evs = [ev.data for ev in evs if ev.kind == "provider_call"]
        started_evs = [ev.data for ev in evs if ev.kind == "job_started"]
        finished_evs = [ev.data for ev in evs if ev.kind == "job_finished"]
        comp_evs = [ev.data for ev in evs if ev.kind == "context_compressed"]

        if run.mode == "provider":
            provider_runs += 1

        req_prompt = 0
        req_completion = 0
        req_total = 0
        req_usage_complete = bool(provider_evs) and len(provider_evs) == state.get("model_calls", 0)
        req_cost_complete = req_usage_complete
        req_cost = 0.0
        req_model_seconds = 0.0
        req_llm_seconds = 0.0
        req_pacing_seconds = 0.0
        req_fallback = bool(state.get("fallback_used", False))
        req_models: list[str] = []

        for call in provider_evs:
            model_name = call.get("model") or state.get("provider_model") or "unknown"
            if model_name not in req_models:
                req_models.append(model_name)
            sec = call.get("seconds")
            if isinstance(sec, int | float):
                req_model_seconds += float(sec)
                model_latencies.append(float(sec))
            llm_sec = call.get("llm_seconds")
            pace_sec = call.get("pacing_seconds")
            if isinstance(llm_sec, int | float):
                req_llm_seconds += float(llm_sec)
            elif isinstance(sec, int | float):
                req_llm_seconds += float(sec)
            if isinstance(pace_sec, int | float):
                req_pacing_seconds += float(pace_sec)
            fallback = bool(call.get("free_model_fallback"))
            if fallback:
                req_fallback = True
                total_fallback_calls += 1

            p_tok, c_tok, t_tok = extract_usage(call.get("usage"))
            if t_tok is None:
                req_usage_complete = False
                req_cost_complete = False
            else:
                req_total += t_tok
                if p_tok is not None and c_tok is not None:
                    req_prompt += p_tok
                    req_completion += c_tok
                else:
                    req_usage_complete = False
                    req_cost_complete = False

            call_cost = estimate_cost(model_name, p_tok, c_tok, pricing=table)
            if call_cost is None:
                req_cost_complete = False
                unpriced_calls += 1
            else:
                req_cost += call_cost
                total_cost += call_cost
                priced_calls += 1

            bucket = per_model.setdefault(
                model_name,
                {
                    "model": model_name,
                    "calls": 0,
                    "fallback_calls": 0,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                    "estimated_usd": 0.0,
                    "all_priced": True,
                    "latencies": [],
                },
            )
            bucket["calls"] += 1
            if fallback:
                bucket["fallback_calls"] += 1
            if t_tok is not None:
                bucket["total_tokens"] += t_tok
            if p_tok is not None and c_tok is not None:
                bucket["prompt_tokens"] += p_tok
                bucket["completion_tokens"] += c_tok
            if call_cost is None:
                bucket["all_priced"] = False
            else:
                bucket["estimated_usd"] = round(bucket["estimated_usd"] + call_cost, 7)
            if isinstance(sec, int | float):
                bucket["latencies"].append(float(sec))

        if req_usage_complete and provider_evs:
            token_known_runs += 1
            total_prompt += req_prompt
            total_completion += req_completion
            total_tokens += req_total
        elif state.get("token_usage_known") and state.get("total_tokens"):
            token_known_runs += 1
            total_tokens += int(state["total_tokens"])
            total_prompt += int(state.get("prompt_tokens", 0))
            total_completion += int(state.get("completion_tokens", 0))
            req_total = int(state["total_tokens"])
            req_prompt = int(state.get("prompt_tokens", 0))
            req_completion = int(state.get("completion_tokens", 0))
            req_usage_complete = True

        active = state.get("active_seconds")
        if isinstance(active, int | float):
            active_latencies.append(float(active))
        tool_db = state.get("tool_db_seconds")
        if not isinstance(tool_db, int | float):
            tool_db = (
                max(0.0, float(active) - req_model_seconds)
                if isinstance(active, int | float)
                else 0.0
            )
        tool_db_f = round(float(tool_db), 4)
        tool_db_latencies.append(tool_db_f)
        total_tool_db_seconds += tool_db_f
        if provider_evs:
            llm_f = round(req_llm_seconds, 4)
            pace_f = round(req_pacing_seconds, 4)
            llm_latencies.append(llm_f)
            pacing_latencies.append(pace_f)
            total_llm_seconds += llm_f
            total_pacing_seconds += pace_f
        else:
            llm_f = 0.0
            pace_f = 0.0

        queue_wait = None
        if started_evs:
            waits = [
                float(ev["queue_wait_seconds"])
                for ev in started_evs
                if isinstance(ev.get("queue_wait_seconds"), int | float)
            ]
            if waits:
                queue_wait = round(sum(waits), 4)
                queue_latencies.extend(waits)

        proc_seconds = None
        if finished_evs:
            procs = [
                float(ev["processing_seconds"])
                for ev in finished_evs
                if isinstance(ev.get("processing_seconds"), int | float)
            ]
            if procs:
                proc_seconds = round(sum(procs), 4)

        compressions = max(len(comp_evs), int(state.get("context_compressions", 0)))
        chars_saved = max(
            sum(int(ev.get("saved_chars", 0)) for ev in comp_evs),
            int(state.get("context_chars_saved", 0)),
        )
        total_compressions += compressions
        total_chars_saved += chars_saved
        total_model_calls += int(state.get("model_calls", 0))
        total_tool_calls += int(state.get("tool_calls", 0))

        items.append(
            {
                "run_id": run.id,
                "mode": run.mode,
                "status": run.status,
                "outcome": (run.final or {}).get("outcome"),
                "model": state.get("provider_model") or (req_models[-1] if req_models else None),
                "models_used": req_models,
                "fallback_used": req_fallback,
                "model_calls": int(state.get("model_calls", 0)),
                "tool_calls": int(state.get("tool_calls", 0)),
                "prompt_tokens": req_prompt if req_usage_complete else None,
                "completion_tokens": req_completion if req_usage_complete else None,
                "total_tokens": req_total if (req_usage_complete or req_total > 0) else None,
                "estimated_usd": round(req_cost, 7)
                if (req_cost_complete and provider_evs)
                else None,
                "queue_wait_seconds": queue_wait,
                "model_seconds": round(req_model_seconds, 4) if provider_evs else 0.0,
                "llm_seconds": llm_f,
                "pacing_seconds": pace_f,
                "tool_db_seconds": tool_db_f,
                "processing_seconds": proc_seconds,
                "active_seconds": round(float(active), 4)
                if isinstance(active, int | float)
                else None,
                "context_compressions": compressions,
                "context_chars_saved": chars_saved,
                "created_at": run.created_at.isoformat(),
            }
        )

    models_summary = [
        {
            "model": entry["model"],
            "calls": entry["calls"],
            "fallback_calls": entry["fallback_calls"],
            "prompt_tokens": entry["prompt_tokens"],
            "completion_tokens": entry["completion_tokens"],
            "total_tokens": entry["total_tokens"],
            "estimated_usd": entry["estimated_usd"] if entry["all_priced"] else None,
            "p50_seconds": _percentile(entry["latencies"], 0.5),
            "p95_seconds": _percentile(entry["latencies"], 0.95),
        }
        for entry in sorted(per_model.values(), key=lambda x: (-x["calls"], x["model"]))
    ]

    all_priced = priced_calls > 0 and unpriced_calls == 0
    return {
        "summary": {
            "total_requests": len(runs),
            "provider_requests": provider_runs,
            "rules_requests": sum(r.mode == "baseline" for r in runs),
            "fixture_requests": sum(r.mode == "fixture" for r in runs),
            "total_model_calls": total_model_calls,
            "total_tool_calls": total_tool_calls,
            "prompt_tokens": total_prompt,
            "completion_tokens": total_completion,
            "total_tokens": total_tokens,
            "token_coverage_known": token_known_runs,
            "token_coverage_total": provider_runs,
            "estimated_usd": round(total_cost, 7) if all_priced else None,
            "priced_calls": priced_calls,
            "unpriced_calls": unpriced_calls,
            "active_p50_seconds": _percentile(active_latencies, 0.5),
            "active_p95_seconds": _percentile(active_latencies, 0.95),
            "model_p50_seconds": _percentile(model_latencies, 0.5),
            "model_p95_seconds": _percentile(model_latencies, 0.95),
            "llm_p50_seconds": _percentile(llm_latencies, 0.5),
            "llm_p95_seconds": _percentile(llm_latencies, 0.95),
            "pacing_p50_seconds": _percentile(pacing_latencies, 0.5),
            "pacing_p95_seconds": _percentile(pacing_latencies, 0.95),
            "tool_db_p50_seconds": _percentile(tool_db_latencies, 0.5),
            "tool_db_p95_seconds": _percentile(tool_db_latencies, 0.95),
            "total_llm_seconds": round(total_llm_seconds, 4),
            "total_pacing_seconds": round(total_pacing_seconds, 4),
            "total_tool_db_seconds": round(total_tool_db_seconds, 4),
            "queue_p50_seconds": _percentile(queue_latencies, 0.5),
            "queue_p95_seconds": _percentile(queue_latencies, 0.95),
            "fallback_calls": total_fallback_calls,
            "context_compressions": total_compressions,
            "context_chars_saved": total_chars_saved,
        },
        "models": models_summary,
        "requests": items,
    }
