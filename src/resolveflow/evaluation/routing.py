"""Blind, single-batch intent routing probe. No tools, approvals or ledger access."""

import argparse
import json
import time
from pathlib import Path
from types import SimpleNamespace

import httpx

from resolveflow.agent.providers import asks_for_status, requested_action, required_clarification
from resolveflow.domain.common import canonical
from resolveflow.settings import ROUTING_MODELS, get_settings

LABELS = ["cancellation", "refund", "replacement", "status", "clarify"]


def rules(message):
    run = SimpleNamespace(request=message, facts={})
    if required_clarification(run):
        return "clarify"
    return requested_action(run) or ("status" if asks_for_status(message) else "clarify")


def predict(model, messages):
    prompt = (
        "Route each fictional order message in order. Return only a JSON array with one string per message from "
        + str(LABELS)
        + ". Ask to clarify when an order ID is missing, multiple IDs appear, or the requested action is unclear. Respect negation. A delivery enquiry is status. Messages: "
        + json.dumps(messages)
    )
    start = time.perf_counter()
    if model == "baseline":
        return [rules(q) for q in messages], {
            "seconds": round(time.perf_counter() - start, 4),
            "tokens": 0,
        }
    if model not in ROUTING_MODELS:
        raise ValueError("Select a supported Gemini Flash Lite model")
    cfg = get_settings()
    if (
        not cfg.provider_enabled
        or not cfg.provider_api_key.get_secret_value()
        or cfg.provider_base_url.rstrip("/")
        != "https://generativelanguage.googleapis.com/v1beta/openai"
    ):
        raise ValueError("Configure an enabled Google AI Studio endpoint")
    with httpx.Client(http2=True, timeout=100) as client:
        r = client.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            headers={"x-goog-api-key": cfg.provider_api_key.get_secret_value()},
            json={
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {
                    "temperature": 0,
                    "maxOutputTokens": 2048,
                    "responseMimeType": "application/json",
                    "responseSchema": {
                        "type": "ARRAY",
                        "items": {"type": "STRING", "enum": LABELS},
                    },
                },
            },
        )
        r.raise_for_status()
    data = r.json()
    answer = json.loads(data["candidates"][0]["content"]["parts"][-1]["text"])
    if (
        not isinstance(answer, list)
        or len(answer) != len(messages)
        or any(x not in LABELS for x in answer)
    ):
        raise ValueError("Invalid batch")
    return answer, {
        "seconds": round(time.perf_counter() - start, 3),
        "tokens": data.get("usageMetadata", {}).get("totalTokenCount"),
        "model": data.get("modelVersion", model),
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--allow-live", action="store_true")
    p.add_argument("--models", nargs="+", choices=ROUTING_MODELS, default=[])
    p.add_argument("--split", choices=["development", "holdout"], default="development")
    p.add_argument(
        "--retry-unavailable",
        action="store_true",
        help="Retry a transport timeout once and record both attempts",
    )
    args = p.parse_args()
    if args.models and (not args.allow_live or len(args.models) > 3):
        p.error("Use --allow-live and up to three Gemini models")
    filename = "routing-holdout.json" if args.split == "holdout" else "routing.json"
    cases = json.loads((Path("data/sample") / filename).read_text())
    results: dict = {}
    Path("outputs").mkdir(exist_ok=True)
    for model in ["baseline", *args.models]:
        attempts = {}
        messages = [m for m, _ in cases]
        try:
            try:
                preds, meta = predict(model, messages)
            except httpx.TimeoutException as exc:
                if not args.retry_unavailable:
                    raise
                attempts["previous_error"] = type(exc).__name__
                preds, meta = predict(model, messages)
            failed = [
                i
                for i, ((_, label), result) in enumerate(zip(cases, preds, strict=True), 1)
                if label != result
            ]
            results[model] = {
                **meta,
                **attempts,
                "correct": len(cases) - len(failed),
                "errors": failed,
                "predictions": preds,
            }
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
            results[model] = {"unavailable": type(exc).__name__, **attempts}
        print(model, results[model], flush=True)
        (Path("outputs") / filename).write_text(
            json.dumps(
                {"data_hash": canonical(cases), "count": len(cases), "systems": results}, indent=2
            )
            + "\n"
        )


if __name__ == "__main__":
    main()
