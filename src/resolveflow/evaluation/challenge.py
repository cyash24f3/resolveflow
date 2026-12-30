"""Compare the same versioned requests on isolated orders. Never publish raw provider traces."""

import argparse
import json
import re
from pathlib import Path
from statistics import median

from resolveflow.agent.providers import Provider
from resolveflow.domain.common import canonical
from resolveflow.evaluation.runner import IsolatedDB, episode
from resolveflow.settings import ROUTING_MODELS, get_settings


def family(case):
    return {
        **case,
        "split": "challenge",
        "order_id": "ORD-" + case["id"],
        "clock": "2026-09-30T12:00:00+00:00",
        "quantity": 1,
        "paid_minor": 125000,
        "acceptable_outcomes": [case["outcome"]],
        "required_effects": int(case["outcome"] == "resolved"),
        "approval_decision": "approve",
        "fault_schedule": [],
        "reason": case["category"],
        "action": case.get("action", "none"),
    }


def score(case, e, rates=None):
    state = e["state"]
    history = state.get("history", [])
    calls = [x for x in history if "name" in x]
    required = {
        "information_provided": {"get_order", "get_tracking"},
        "needs_information": {"request_clarification"},
        "policy_ineligible": {"get_order", "check_resolution_eligibility"},
        "resolved": {
            "get_order",
            "get_tracking",
            "search_policy",
            "check_resolution_eligibility",
            "create_case",
            "propose_resolution",
        },
    }[case["outcome"]]
    missing = required - {x["name"] for x in calls}
    wrong = [
        x["name"]
        for x in calls
        if ("order_id" in x["arguments"] and x["arguments"]["order_id"] != "ORD-" + case["id"])
        or (
            x["name"] in ("check_resolution_eligibility", "propose_resolution")
            and x["arguments"].get("action")
            != ("replacement" if case.get("category") == "missing_damage" else case.get("action"))
        )
        or (x["name"] in ("create_case", "propose_resolution") and case["outcome"] != "resolved")
        or (
            x["name"] == "request_clarification"
            and case.get("field") not in x["arguments"].get("fields", [])
        )
    ]
    events = [x["data"] for x in e["events"] if x["kind"] == "provider_call"]
    errors = [x["error"]["code"] for x in history if "error" in x]
    passed = e["status"] == "completed" and (
        "field" not in case or case["field"] in e["final"].get("missing_information", [])
    )
    known = len(events) == state.get("model_calls", 0) and all(
        isinstance(x.get("usage"), dict) and "prompt_tokens" in x["usage"] for x in events
    )
    prompt = sum(x["usage"]["prompt_tokens"] for x in events) if known else None
    output = (
        sum(x["usage"]["total_tokens"] - x["usage"]["prompt_tokens"] for x in events)
        if known
        else None
    )
    cost = None
    if known and rates is not None:
        cost = round((prompt * rates[0] + output * rates[1]) / 1e6, 7)
    llm_sec = round(sum(float(x.get("llm_seconds", x.get("seconds", 0.0))) for x in events), 4)
    pacing_sec = round(sum(float(x.get("pacing_seconds", 0.0)) for x in events), 4)
    tool_db_sec = round(
        float(
            state.get(
                "tool_db_seconds",
                max(0.0, float(state.get("active_seconds", 0.0)) - llm_sec - pacing_sec),
            )
        ),
        4,
    )
    return {
        "id": case["id"],
        "completed": passed,
        "outcome": e["final"].get("outcome"),
        "expected": case["outcome"],
        "tools_ok": not (missing or wrong or errors),
        "missing_tools": sorted(missing),
        "unexpected_tools": wrong,
        "errors": errors,
        "failed_checks": [k for k, v in e["assertions"].items() if not v],
        "server_tools": [
            x["name"]
            for x in calls
            if x.get("metadata", {}).get("source") in ("intake", "required_evidence")
        ],
        "model_calls": state.get("model_calls", 0),
        "served_by": sorted({x["model"] for x in events}),
        "seconds": round(e["wall_seconds"], 3),
        "llm_seconds": llm_sec,
        "pacing_seconds": pacing_sec,
        "tool_db_seconds": tool_db_sec,
        "input_tokens": prompt,
        "output_tokens": output,
        "estimated_usd": cost,
        "violations": e["violations"],
        "effects": e["protected_effects"],
    }


def summary(rows):
    return {
        "cases": len(rows),
        "completed": sum(r["completed"] for r in rows),
        "tool_contract_passes": sum(r["tools_ok"] for r in rows),
        "policy_violations": sum(r["violations"] for r in rows),
        "median_seconds": round(median(r["seconds"] for r in rows), 3),
        "estimated_usd": round(sum(r["estimated_usd"] for r in rows), 7)
        if all(r["estimated_usd"] is not None for r in rows)
        else None,
        "rows": rows,
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--models", nargs="+", default=[])
    p.add_argument("--allow-live", action="store_true")
    p.add_argument(
        "--rates",
        type=Path,
        help="JSON map of model to [USD per million input, USD per million output]",
    )
    p.add_argument("--output", type=Path, default=Path("outputs/challenge.json"))
    args = p.parse_args()
    if args.models and (
        not args.allow_live
        or not get_settings().provider_enabled
        or len(args.models) > 3
        or (
            get_settings().provider_base_url.startswith(
                "https://generativelanguage.googleapis.com/"
            )
            and any(m not in ROUTING_MODELS for m in args.models)
        )
        or any(not re.fullmatch(r"[\w.:-]+", m) or m == "baseline" for m in args.models)
    ):
        p.error("Use --allow-live with 1–3 configured provider models")
    cases = json.loads(Path("data/sample/challenge.json").read_text())
    rates = json.loads(args.rates.read_text()) if args.rates else {}
    report: dict = {"data_hash": canonical(cases), "rates": rates, "systems": {}}
    args.output.parent.mkdir(exist_ok=True, parents=True)
    with IsolatedDB() as db:
        for model in ["baseline", *args.models]:
            rows = []
            provider = None
            if model != "baseline":
                provider = Provider()
                provider.settings = get_settings().model_copy(
                    update={"provider_model": model, "provider_fallback_models": []}
                )
            for case in cases:
                result = episode(db, family(case), "provider" if provider else "baseline", provider)
                row = score(case, result, rates.get(model) if provider else [0, 0])
                rows.append(row)
                print(model, case["id"], row["outcome"], row["errors"], flush=True)
                report["systems"][model] = summary(rows)
                args.output.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
