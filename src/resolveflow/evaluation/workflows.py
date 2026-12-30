"""Measured investigations with isolated data and the configured failover path."""

import argparse
import json
import math
from pathlib import Path
from statistics import median

from resolveflow.agent.providers import Provider
from resolveflow.domain.common import canonical
from resolveflow.evaluation.challenge import family, score
from resolveflow.evaluation.runner import IsolatedDB, episode
from resolveflow.settings import get_settings

DATA = Path("data/sample/workflows.json")


def summarize(rows):
    timings = sorted(r["seconds"] for r in rows)
    usage = [r for r in rows if r["input_tokens"] is not None and r["output_tokens"] is not None]
    out = {
        "attempted": len(rows),
        "completed": sum(r["completed"] for r in rows),
        "tools_ok": sum(r["tools_ok"] for r in rows),
        "policy_violations": sum(r["violations"] for r in rows),
        "unavailable": sum(r["outcome"] == "provider_unavailable" for r in rows),
        "with_model_response": sum(bool(r["served_by"]) for r in rows),
        "model_calls": sum(r["model_calls"] for r in rows),
        "effects": sum(r["effects"] for r in rows),
        "usage_coverage": len(usage),
        "reported_tokens": sum(r["input_tokens"] + r["output_tokens"] for r in usage),
        "median_seconds": round(median(timings), 3) if timings else None,
        "p95_seconds": timings[math.ceil(0.95 * len(rows)) - 1] if timings else None,
    }
    if rows and all("llm_seconds" in r for r in rows):
        out["latency_breakdown"] = {
            "llm_median_seconds": round(median(r["llm_seconds"] for r in rows), 4),
            "pacing_median_seconds": round(median(r["pacing_seconds"] for r in rows), 4),
            "tool_db_median_seconds": round(median(r["tool_db_seconds"] for r in rows), 4),
            "llm_total_seconds": round(sum(r["llm_seconds"] for r in rows), 4),
            "pacing_total_seconds": round(sum(r["pacing_seconds"] for r in rows), 4),
            "tool_db_total_seconds": round(sum(r["tool_db_seconds"] for r in rows), 4),
        }
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--allow-live", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument(
        "--case-ids", nargs="+", help="Replay specific case IDs in a separate report"
    )
    parser.add_argument("--output", type=Path, default=Path("outputs/workflows.json"))
    args = parser.parse_args()
    cfg = get_settings()
    if args.allow_live and not cfg.provider_enabled:
        parser.error("Enable the model provider first")
    cases = json.loads(DATA.read_text())
    if args.case_ids:
        if args.output == Path("outputs/workflows.json"):
            parser.error("Choose a separate --output for a partial replay")
        cases = [c for c in cases if c["id"] in args.case_ids]
        if len(cases) != len(args.case_ids):
            parser.error("Unknown or duplicate case IDs")
    protocol = {
        "data_hash": canonical(cases),
        "scheduled": len(cases),
        "models": [cfg.provider_model, *cfg.provider_fallback_models] if args.allow_live else [],
        "timeout_seconds": cfg.provider_timeout_seconds,
        "retries": cfg.provider_max_retries,
        "interval_seconds": cfg.provider_min_interval_seconds,
    }
    path = args.output
    path.parent.mkdir(exist_ok=True, parents=True)
    data: dict = (
        json.loads(path.read_text()) if args.resume else {"protocol": protocol, "systems": {}}
    )
    if data["protocol"] != protocol:
        parser.error("Data or provider configuration changed")
    with IsolatedDB() as db, Provider.connection() as client:
        for mode in ["provider", "baseline"] if args.allow_live else ["baseline"]:
            rows = data["systems"].get(mode, {}).get("rows", [])
            if [r["id"] for r in rows] != [c["id"] for c in cases[: len(rows)]]:
                parser.error("Invalid resume file")
            for c in cases[len(rows) :]:
                result = episode(
                    db, family(c), mode, Provider(client) if mode == "provider" else None
                )
                row = score(c, result, None if mode == "provider" else [0, 0])
                rows.append(row)
                data["systems"][mode] = {"summary": summarize(rows), "rows": rows}
                tmp = path.with_suffix(".tmp")
                tmp.write_text(json.dumps(data, indent=2) + "\n")
                tmp.replace(path)
                print(
                    mode,
                    c["id"],
                    row["outcome"],
                    row["completed"],
                    row["tools_ok"],
                    row["model_calls"],
                    row["served_by"],
                    row["seconds"],
                    flush=True,
                )
                if len(rows) >= 3 and all(
                    r["outcome"] == "provider_unavailable" for r in rows[-3:]
                ):
                    raise SystemExit(
                        "Three consecutive outages. Resume with --resume when available."
                    )


if __name__ == "__main__":
    main()
