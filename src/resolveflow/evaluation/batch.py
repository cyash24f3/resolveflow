"""Evaluate one frozen set of support messages without exposing labels to the model."""

import argparse
import json
import time
from pathlib import Path

import httpx

from resolveflow.domain.common import canonical
from resolveflow.evaluation.routing import predict, rules
from resolveflow.settings import HOSTED_GEMINI, get_settings

DATA = Path("data/sample/requests.json")


def metrics(rows, key):
    scored = [r for r in rows if r.get(key) is not None]
    return {
        "scheduled": len(rows),
        "returned": len(scored),
        "correct": sum(r[key] == r["expected"] for r in scored),
        "unavailable": len(rows) - len(scored),
    }


def run(cases, output, live, *, pause=time.sleep, resume=False):
    rows = [
        {"index": i, "expected": expected, "rules": rules(message)}
        for i, (message, expected) in enumerate(cases)
    ]
    result = {
        "data_hash": canonical(cases),
        "rules": metrics(rows, "rules"),
        "rows": rows,
        "batches": [],
    }
    if resume:
        previous = json.loads(output.read_text())
        if (
            not live
            or previous["data_hash"] != result["data_hash"]
            or previous["model"] != HOSTED_GEMINI
        ):
            raise ValueError("Restore the original provider and message set")
        for row, saved in zip(rows, previous["rows"], strict=True):
            if any(row[k] != saved[k] for k in row):
                raise ValueError("Baseline or message changed")
            if "gemini" in saved:
                row["gemini"] = saved["gemini"]
        result["batches"] = previous["batches"]
    if live:
        result["model"] = HOSTED_GEMINI
        for start in range(0, len(cases), 20):
            if all("gemini" in row for row in rows[start : start + 20]):
                continue
            if any("gemini" in row for row in rows[start : start + 20]):
                raise ValueError("Partial batch cannot be replaced")
            if start:
                pause(6)
            messages = [m for m, _ in cases[start : start + 20]]
            meta: dict = {"start": start, "size": len(messages)}
            for attempt in range(2):
                try:
                    answers, stats = predict(HOSTED_GEMINI, messages)
                    meta.update(stats)
                    for i, value in enumerate(answers, start):
                        rows[i]["gemini"] = value
                    break
                except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError) as exc:
                    meta.setdefault("errors", []).append(
                        f"HTTP {exc.response.status_code}"
                        if isinstance(exc, httpx.HTTPStatusError)
                        else type(exc).__name__
                    )
                    if attempt or not isinstance(exc, httpx.TransportError):
                        break
                    pause(6)
            result["batches"].append(meta)
            result["gemini"] = metrics(rows, "gemini")
            print(start, meta, flush=True)
            output.write_text(json.dumps(result, indent=2) + "\n")
    if live:
        result["gemini"] = metrics(rows, "gemini")
    output.write_text(json.dumps(result, indent=2) + "\n")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--allow-live", action="store_true")
    p.add_argument("--resume", action="store_true")
    p.add_argument("--output", type=Path, default=Path("outputs/routing-120.json"))
    args = p.parse_args()
    if args.allow_live and not get_settings().provider_enabled:
        p.error("Enable the Google AI Studio provider to run live cases")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    run(json.loads(DATA.read_text()), args.output, args.allow_live, resume=args.resume)


if __name__ == "__main__":
    main()
