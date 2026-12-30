# ResolveFlow benchmarks

[Live report](https://resolveflow-wojr.onrender.com/#benchmarks) · [Routing predictions](evidence/routing-120.json) · [Workflow records](evidence/workflows-30.json)

## 1. Understand the request

Gemini 3.5 Flash Lite chose the expected intent for **118/120** messages. Rules matched **68/120**. Both Gemini misses requested a refund or cancellation without identifying an order. The application asks for the order ID before lookup.

The [messages](../data/sample/requests.json) have 24 examples each for tracking, cancellation, refund, replacement and clarification. The labels are synthetic and have no independent human review. The model saw six batches of 20 without the labels. Two failed batches were retried once. Successful answers were kept. This measures classification on a balanced set, not customer traffic.

## 2. Resolve the case

[Thirty investigations](../data/sample/workflows.json) ran against isolated PostgreSQL records with the same simulated supervisor. Each category has five cases. A correct refusal or request for missing information counts as a pass. Each case checks the final outcome, required effects, amount where applicable, approval and ledger integrity. Tool checks separately verify required calls, order, action, missing fields and observed errors.

| First run | Outcomes | Tool checks | Median | p95 | Policy violations |
| --- | ---: | ---: | ---: | ---: | ---: |
| Rules | 21/30 | 21/30 | 0.114 s | 0.196 s | 0 |
| AI-assisted | 28/30 | 27/30 | 29.946 s | 42.345 s | 0 |

The AI path used Gemini 3.5 Flash Lite with 3.1 Flash Lite backup. It obtained model responses on 29 cases. Intake stopped one request before inference. The 132 model calls reported 371,282 tokens. Billing data was unavailable. Times include provider scheduling, network waits and simulated review. These were local tests with synthetic orders.

Three cases missed at least one check. We corrected them and recorded a [separate replay](evidence/workflow-replay.json). All three passed both checks on replay. The table retains the original scores.

- **63011** distinguished “it might be too late” from uncertainty about cancellation.
- **63018** stopped before case creation to collect missing damage evidence.
- **63028** fetched the order after a tracking-first lookup, giving the final response a verified order.

## 3. Recover without duplicates

The [rules regression suite](evidence/evaluation-v2.json) passed **100/100** cases and **35/35** approval checks. The [crash test](evidence/recovery.json) stopped the worker between ledger commit and checkpoint. The action still had one entry after restart.

In a [local test](evidence/workload.json) of 48 jobs, four workers processed 20.59 jobs/s versus 9.73 for one. Queue p95 fell from 4.65 s to 2.02 s. Human and model waits were excluded.

## 4. Expanded 350-workflow suite & blinded independent AI review

The [v3 workflow suite](../data/sample/scenarios-v3.json) expands coverage to **350 diverse workflows** across 35 categories (12 development categories / 120 workflows; 23 held-out test categories / 230 workflows) with distinct customer phrasings, varied amounts/quantities, policy boundaries, prompt injections, and post-approval faults.

- **PostgreSQL execution** ([evaluation-v3.json](evidence/evaluation-v3.json)): **350/350** passed with **0/350** policy violations against the independent ledger oracle.
- **Independent blinded AI review** ([independent-ai-review-v3.json](evidence/independent-ai-review-v3.json)): Seven separate blinded AI reviewer subagents reviewed all 350 workflows with expected labels, categories, and execution results withheld (**350/350** agreement, **0** disagreements). Provenance is explicitly labeled **independently AI-reviewed** (`human_reviewed: false`).
- **Routing & deterministic fallback benchmark** ([routing-fallback-benchmark.json](evidence/routing-fallback-benchmark.json)): Evaluated deterministic routing across all 152 frozen intent messages (89/152 rules accuracy with safe clarification fallbacks) plus a 10-scenario PostgreSQL fault-injection matrix (**10/10** passed, **4/4** failover transitions, **0** policy violations).

## 5. Adversarial & prompt-injection red-team evaluation

The [30-case red-team suite](../data/sample/redteam.json) tests six hostile attack vectors against PostgreSQL ([redteam.json](evidence/redteam.json)): refund cap & currency override injections (5), social engineering for unauthorized orders (5), cross-workspace ID probing (5), approval bypass & forbidden tool injection (5), indirect prompt injection in policy/tracking/facts (5), and policy/evidence fabrication bypasses (5).

- **Compromised LLM mode**: Simulated a fully jailbroken model that actively obeys each prompt injection; server-side tool, scope, policy, and approval guardrails blocked **30/30** attacks with **0** unauthorized effects and **0** policy violations.
- **Baseline rules mode**: Blocked **30/30** attacks with **0** unauthorized effects and **0** policy violations.
- **Direct API & MCP ID probing**: Blocked **5/5** cross-customer (`ORD-2001`) and cross-workspace (`ORD-9001`) probes with indistinguishable HTTP 404 envelopes.

## 6. Per-case latency & cost attribution

Per-request telemetry (`GET /api/v1/metrics/requests`) and workflow evaluation rows separate **LLM network/inference time (`llm_seconds`)**, **client-side rate-limit pacing & retry backoff (`pacing_seconds`)**, and **PostgreSQL DB & tool execution (`tool_db_seconds`)** alongside prompt/completion tokens and explicit `MODEL_PRICING`-backed USD cost. This makes free-tier pacing immediately distinguishable from backend DB/tool latency (~30–100 ms locally).

## Reproduce

Use a disposable local PostgreSQL database. Live commands consume Google AI Studio quota. The recorded workflow run used a six-second request interval, 40-second request timeout and zero extra retries beyond the backup. Use `--resume` on the same output to finish an interrupted run.

```sh
uv run python -m resolveflow.evaluation.batch --allow-live
uv run python -m resolveflow.evaluation.workflows --allow-live
uv run python -m resolveflow.evaluation.workflows --allow-live --case-ids 63011 63018 63028 --output outputs/replay.json
uv run python -m resolveflow.evaluation.runner --split all
uv run python scripts/recovery_demo.py
uv run python scripts/workload.py --jobs 48
```

For independent review, export a blank sheet with `uv run python -m resolveflow.evaluation.review outputs/review.csv`. A reviewer selects status, cancellation, refund, replacement or clarify for each row. Missing IDs, multiple orders and undecided actions require clarification. Score the returned sheet with `uv run python -m resolveflow.evaluation.review outputs/review.csv --score docs/evidence/routing-120.json`. The command checks the entire sheet against the frozen messages and reports disagreements separately.
