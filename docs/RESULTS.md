# ResolveFlow checks

[Case results](../src/resolveflow/web/benchmarks.json) · [First attempt](evidence/first-pass.json) · [Queue profile](evidence/workload.json)

## Where the model helps

Each Gemini model received the same [12 messages](../data/sample/routing.json) in one JSON batch without the labels. The baseline used the application's intent rules. Gemini 3.5 Flash Lite and 3.1 Flash Lite each chose 11 of 12 routes correctly. Rules matched 5 of 12. Both models wanted to replace a lamp without an order ID. The server now requests that ID before any lookup.

These are synthetic cases with author-defined labels. This measures routing only. A batch took 1.37 s for one model and 151.84 s for the other, including network waits. One observation cannot establish typical latency.

## Full investigations

The [eight separate requests](../data/sample/challenge.json) use isolated PostgreSQL records and a simulated supervisor. Completion requires the expected outcome, clarification field where specified, correct ledger effect and approval checks. Tool checks cover required operations, order and action mismatches, and recorded errors.

* In the initial trial the two Gemini Flash Lite versions each completed 1/8. Each returned seven provider-unavailable outcomes with a 25 s request timeout and retries disabled. These are availability failures. The browser defaults to rules and allows an explicit restart after a failed AI run.
* Local Qwen3.5 9B initially completed 6/8. It guessed an order and picked a remedy for an undecided customer in separate cases. Intake now pauses on missing or multiple order IDs and competing remedies. The server retrieves tracking after an order read.
* In the regression replay the Qwen workflow passed 8/8 outcomes and 8/8 tool checks, including two cases handled without inference. It used 25 model calls and 63,365 reported tokens. Median elapsed time was 19.829 s. Rules passed 6/8 at 0.176 s median. They asked for clarification on “call off” and “send another one”.

This replay includes fixes prompted by those cases. It does not establish general accuracy. The original 100-case regression suite tests deterministic behavior separately.

## System tests

A local PostgreSQL 17 container processed bursts of 48 baseline jobs, split between clarification, status and cancellation up to review. Each delivery used a worker-owned checkpoint connection. Human and provider waits were excluded.

| Workers | Jobs/s | p95 queue wait | Wrong outcomes |
|---|---:|---:|---:|
| 1 | 9.73 | 4.65 s | 0 |
| 2 | 17.33 | 2.47 s | 0 |
| 4 | 20.59 | 2.02 s | 0 |

A separate 45 s local k6 run ramped to eight virtual users. It made 764 authenticated dashboard reads and two setup requests. All 766 succeeded, with 30.85 ms p95 across requests. These figures describe a small local database. The request list now reads effects in one batched query per page. The [crash test](evidence/recovery.json) stopped a worker between committing a change and saving a checkpoint. Restart retained one ledger entry.

## Repeat locally

Use a disposable local database. Results go to the ignored outputs directory. The k6 script expects a local guest demo on port 51289 with PUBLIC_DEMO_ENABLED=true and COOKIE_SECURE=false on Docker Desktop.

```sh
uv run python scripts/check_upgrade.py
uv run python scripts/workload.py --jobs 48
uv run python -m resolveflow.evaluation.challenge
docker run --rm -i grafana/k6:1.2.3 run --quiet - < scripts/read_load.js
```

Live commands send fictional messages and may consume provider quota. Configure the selected provider in the server environment. The routing probe requires a Google AI Studio key and the Google OpenAI-compatible base URL. The workflow comparison disables model fallback. Pass `--rates rates.json` to the challenge with a JSON map of each model to its input and output USD rates per million tokens. Unknown cost stays null. No actual invoice is inferred.

```sh
uv run python -m resolveflow.evaluation.routing --allow-live --models gemini-3.5-flash-lite gemini-3.1-flash-lite
uv run python -m resolveflow.evaluation.challenge --allow-live --models gemini-3.5-flash-lite gemini-3.1-flash-lite
```

For the local Qwen replay, use an Ollama endpoint with model qwen3.5:9b, reasoning effort none, output budget 3072, no transport retries and a 90 s request timeout.
