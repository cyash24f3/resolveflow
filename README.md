# ResolveFlow

**Crash-safe support operations agent** in a fictional business sandbox. Investigate an order, verify deterministic policy eligibility, collect missing evidence, and require hash-bound human supervisor approval before committing any simulated refund, cancellation, or replacement to an immutable PostgreSQL ledger.

[Try the sandbox](https://resolveflow-wojr.onrender.com/) · [Benchmarks](https://resolveflow-wojr.onrender.com/#benchmarks) · [Test results](docs/RESULTS.md) · [API](docs/API.md) · [Architecture](docs/ARCHITECTURE.md)

## Operator → Supervisor Approval Flow

![ResolveFlow operator to supervisor approval flow](docs/assets/approval-flow.gif)

## Crash-Safe Architecture

![ResolveFlow crash-safe architecture](docs/assets/architecture.svg)

| Verification | Measured Result | Evidence |
| --- | --- | --- |
| Live Gemini routing & workflow benchmark | **118/120** intent routing (vs. 68/120 rules), **28/30** end-to-end cases passed (vs. 21/30 rules), **0 policy violations** | [RESULTS.md](docs/RESULTS.md), [workflows-30.json](docs/evidence/workflows-30.json) |
| Automated unit, integration & AI safety tests | **192/192 passed** | [CI workflow](.github/workflows/ci.yml) |
| Adversarial & prompt-injection red-team suite | **30/30 attacks blocked** (simulated jailbroken LLM + rules), **5/5** API/MCP ID probes blocked (`uniform 404`) | [redteam.json](docs/evidence/redteam.json) |
| Deterministic rules regression harness (v3) | **350/350 passed** (rules baseline, `model: null`), **0 violations**; **350/350** blinded AI-review agreement (`human_reviewed: false`) | [evaluation-v3.json](docs/evidence/evaluation-v3.json), [independent-ai-review-v3.json](docs/evidence/independent-ai-review-v3.json) |
| Model routing & deterministic failover matrix | **10/10 fault scenarios passed** (429/503/timeout/connect failover + rules recovery), **0 violations** | [routing-fallback-benchmark.json](docs/evidence/routing-fallback-benchmark.json) |
| Worker crash recovery (kill after ledger commit) | **0 duplicate effects** after restart | [recovery.json](docs/evidence/recovery.json) |
| Concurrent PostgreSQL worker throughput | **20.6 jobs/s** across 4 workers; **240/240** mixed workload passed | [workload.json](docs/evidence/workload.json) |

## Run locally

Use uv and Docker Compose. Bootstrap creates local credentials in `.env`.

```sh
uv sync --frozen
uv run python scripts/bootstrap.py
docker compose up -d --build
```

Open [localhost:8090](http://localhost:8090). Start a damaged-item case, watch live SSE step progress, then switch to the supervisor view to approve or reject the hash-bound proposal. Payments and shipments are simulated.

[Policy](docs/POLICY.md) · [Evaluation](docs/EVALUATION.md) · [Deployment](docs/DEPLOYMENT.md)

## Operations, Latency & Cost Desk

Sign in as a developer and open **Operations** to inspect worker heartbeats, queue depth, delivery throughput, per-request token usage, estimated cost (`unpriced` unless `MODEL_PRICING` is configured), and a 3-way latency breakdown separating **LLM inference**, **free-tier pacing / retry wait**, and **PostgreSQL DB & tool execution**.

![Operations and cost telemetry desk](docs/assets/operations-telemetry.png)

For existing installations, run `uv sync --frozen` and `uv run python -m resolveflow.cli init` before starting the updated API and worker. Initialization applies migrations through 007 and repairs investigations stranded by earlier retry exhaustion while preserving committed effects. See [operational settings and Stripe sandbox setup](docs/API.md#worker-health-and-recovery).

## MCP Server, Red-Team & Evaluation Commands

Run the read-only, scope-enforced MCP server for order and policy tools:

```sh
uv run resolveflow-mcp --workspace demo --customers C-100
```

Run the adversarial red-team suite, AI safety regression tests, model-routing/fallback benchmarks, expanded 350-workflow evaluation, and concurrency/crash recovery checks against local PostgreSQL:

```sh
uv run python -m resolveflow.evaluation.redteam
uv run pytest -q tests/test_ai_safety.py tests/test_redteam_eval.py tests/test_mcp_server.py tests/test_compression_and_telemetry.py
uv run python -m resolveflow.evaluation.routing_benchmark
uv run python -m resolveflow.evaluation.scenarios_v3
uv run python scripts/mixed_workload.py --jobs 240
uv run python scripts/recovery_demo.py
```

CI also runs Chromium against a real API and worker (`uv run playwright install chromium && uv run python scripts/browser_smoke.py`).
