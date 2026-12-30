# ResolveFlow benchmarks

[Live report](https://resolveflow-wojr.onrender.com/#benchmarks) · [Recorded answers](evidence/benchmark-cases.json)

## 1. Understand the request

Gemini 3.5 Flash Lite identified the requested action in **18 of 20 messages**. Rules got **12 of 20** right. Both received the same [synthetic messages](../data/sample/routing-holdout.json), four each for status, cancellation, replacement, refund and clarification. The model received one batch without labels. No order tools ran.

Gemini corrected eight rules errors, including “void it”, and missed two cases the rules handled correctly. It treated an open-ended question as a status request and selected a refund without an order ID. The server requires the ID before lookup.

These are author-labeled examples. The score measures intent recognition. In an earlier [eight-case workflow trial](evidence/first-pass.json), seven requests hit provider availability errors and one completed with this model. The application records failures separately and offers a fresh rules-only run.

## 2. Check the decision

The [rules suite](evidence/evaluation-v2.json) passed **100 of 100** cases, including all **35 approval checks**, with zero policy violations. Each case uses isolated orders and checks the outcome, approval and ledger changes. No model calls are involved. The 100 cases include development examples.

## 3. Recover without duplicates

The [recovery test](evidence/recovery.json) stopped a worker after the ledger transaction committed and before the next checkpoint. Restarting the worker left one entry for the action.

In a [local PostgreSQL test](evidence/workload.json) of 48 jobs, four workers processed 20.59 jobs/s compared with 9.73 for one. The 95th percentile queue wait fell from 4.65 s to 2.02 s. Human and model waits were excluded.

## Reproduce

Use a disposable local PostgreSQL database. The last command sends synthetic messages to Google AI Studio and consumes provider quota.

```sh
uv run python -m resolveflow.evaluation.runner --split all --systems baseline
uv run python scripts/recovery_demo.py
uv run python scripts/workload.py --jobs 48
uv run python -m resolveflow.evaluation.routing --split holdout --allow-live --models gemini-3.5-flash-lite
```
