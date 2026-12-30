"""A small, sequential dashboard probe with one fresh sandbox session."""

import argparse
import json
import math
import statistics
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx


def sample(client, count=20):
    started = time.perf_counter()
    client.get("ready", timeout=120).raise_for_status()
    ready_ms = round(1000 * (time.perf_counter() - started), 2)
    guest = client.post("auth/guest", json={"role": "operator"}, timeout=45)
    guest.raise_for_status()
    durations = []
    failures = 0
    for _ in range(count):
        time.sleep(0.5)
        start = time.perf_counter()
        try:
            response = client.get("runs")
            response.raise_for_status()
            if not isinstance(response.json()["items"], list):
                raise ValueError("Unexpected request history")
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            failures += 1
            continue
        durations.append(round(1000 * (time.perf_counter() - start), 2))
    return {
        "ready_ms": ready_ms,
        "reads": count,
        "failures": failures,
        "median_ms": statistics.median(durations) if durations else None,
        "p95_ms": sorted(durations)[math.ceil(len(durations) * 0.95) - 1] if durations else None,
        "samples_ms": durations,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:51290")
    parser.add_argument("--output", type=Path, default=Path("outputs/read-sample.json"))
    args = parser.parse_args()
    target = urlsplit(args.base_url)
    if target.scheme != "https" and target.hostname not in ("127.0.0.1", "localhost", "::1"):
        parser.error("Use a local or HTTPS sandbox")
    with httpx.Client(
        http2=True, base_url=args.base_url.rstrip("/") + "/api/v1/", timeout=15
    ) as client:
        metrics = sample(client)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(metrics, indent=2) + "\n")
    print(json.dumps(metrics))
    if metrics["failures"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
