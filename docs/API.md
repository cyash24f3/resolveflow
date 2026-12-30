# Working API examples

OpenAPI is served at `/openapi.json`, Swagger at `/docs`, all application endpoints at `/api/v1`. JSON requests use bounded bodies and reject unknown fields. Successful requests include `X-Request-ID`; error envelopes include `request_id`, `error.code` and `error.message`. Pagination is bounded; event cursors are stable monotonically increasing IDs. No UI cookie contains a provider key.

Examples below use local demo role login. Remote named accounts use `/auth/login` with username, role and password. The public deployment also supports `POST /auth/guest` with an operator/supervisor role; that endpoint creates or resumes only the visitor’s isolated workspace. Replace placeholders manually, without committing passwords.

```sh
curl -c /tmp/rf-cookies -X POST http://localhost:8090/api/v1/auth/demo/operator
# Copy the csrf value from the JSON into CSRF locally.
export CSRF='CSRF_FROM_LOGIN'
curl -b /tmp/rf-cookies -H "X-CSRF-Token: $CSRF" -H 'Content-Type: application/json' \
  -d '{"customer_id":"C-100","message":"My lamp arrived damaged. Please replace it.","mode":"fixture","idempotency_key":"example-request-0001"}' \
  http://localhost:8090/api/v1/runs
curl -b /tmp/rf-cookies http://localhost:8090/api/v1/runs/RUN_ID
curl -b /tmp/rf-cookies -H "X-CSRF-Token: $CSRF" -H 'Content-Type: application/json' \
  -d '{"facts":{"order_id":"ORD-1001"},"idempotency_key":"example-clarify-0001"}' \
  http://localhost:8090/api/v1/runs/RUN_ID/clarification
# Once the run asks for damage evidence:
curl -b /tmp/rf-cookies -H "X-CSRF-Token: $CSRF" -H 'Content-Type: application/json' \
  -d '{"facts":{"damage_description":"Customer reports a crack","damage_reported_at":"2026-09-10T10:00:00+00:00","photo_reviewed":true},"idempotency_key":"example-clarify-0002"}' \
  http://localhost:8090/api/v1/runs/RUN_ID/clarification
# Switch to supervisor; copy the new csrf token into CSRF.
curl -c /tmp/rf-cookies -X POST http://localhost:8090/api/v1/auth/demo/supervisor
curl -b /tmp/rf-cookies http://localhost:8090/api/v1/proposals/PROPOSAL_ID
curl -b /tmp/rf-cookies -H "X-CSRF-Token: $CSRF" -H 'Content-Type: application/json' \
  -d '{"decision":"approve","expected_revision":1,"expected_hash":"EXACT_HASH_FROM_PROPOSAL"}' \
  http://localhost:8090/api/v1/proposals/PROPOSAL_ID/decision
curl -b /tmp/rf-cookies http://localhost:8090/api/v1/sandbox
```

An approval request contains no action amount or quantity. Those exist only in the persisted proposal. Same request key/payload returns the existing run; changed payload returns 409. Same clarification or approval decision retries return the existing result. Competing decisions have one transactional winner. Record-scope failures return indistinguishable 404 responses for unauthorized and nonexistent records.

Developer endpoints: `/runs/{id}/trace`, `/metrics`, `/metrics/requests`, `/evaluations`, and eligible `/runs/{id}/retry`. Operators can inspect concise observations and actual committed effects, not full protected traces. `/runs/{id}/cancel` prevents new effects once its lock wins. Health `/health` is liveness; `/ready` checks DB, checkpoint table and initialization; provider status is reported separately as disabled or configured-but-unverified.

`GET /api/v1/metrics/requests` returns developer-scoped per-request token, cost, latency, model-fallback, and context-compression telemetry (filterable by `mode` and `limit`). Estimated USD is reported only when both token usage and explicit `MODEL_PRICING` rates are configured; otherwise cost remains `null` (`unpriced`).

## Read-only MCP server

Run the scope-enforced Model Context Protocol server over stdio or Streamable HTTP:

```sh
uv run resolveflow-mcp --workspace demo --customers C-100
```

The MCP server exposes read-only order, shipment, policy, and deterministic eligibility tools (`list_orders`, `get_order`, `get_tracking`, `search_policy`, `list_policies`, `check_resolution_eligibility`) plus `resolveflow://policies` and `resolveflow://orders/{order_id}` resources. Protected financial mutations and supervisor approvals are never exposed over MCP.

Public configuration is available at `GET /config`. `POST /auth/logout` revokes the session server-side. `POST /runs/{id}/reinvestigate` accepts a new `idempotency_key` and optional corrected facts for an eligible failed, escalated, cancelled or expired investigation. It returns a new run; old proposals and approvals remain immutable.

## Refund estimates

`GET /api/v1/proposals/{proposal_id}/estimate` requires access to the proposal. It returns integer minor-unit estimates for USD, EUR and GBP plus the reference date. The server reads INR rates from [Frankfurter](https://api.frankfurter.dev/v1/latest?base=INR&symbols=USD,EUR,GBP). Only currency codes leave the server. Rates are cached for one hour. Missing, invalid or stale data returns HTTP 503. The proposal, supervisor decision and ledger always use the original INR amount.

## Worker health and recovery

`GET /api/v1/health` reports API liveness. `GET /api/v1/ready` requires a seeded database, the checkpoint table and a responsive worker. The claim loop records process capacity and occupied slots every five seconds, independently of lease renewal. Readiness returns HTTP 503 with `status=degraded` if any of these conditions hold.

- No process has reported within `WORKER_TIMEOUT_SECONDS` (default 45).
- The oldest eligible job has waited at least `QUEUE_AGE_LIMIT_SECONDS` (default 120). Expired leases count from expiry. Future jobs and human review waits are excluded.
- A running job still has a valid lease but its investigation has made no progress for longer than `MAX_ACTIVE_SECONDS + JOB_LEASE_SECONDS`.

`GET /api/v1/metrics` requires a developer. Worker capacity is shared across the service. Job details, run counts and events respect the session's workspace and customer assignments. The rolling hour includes successful deliveries that paused for human input. Retry frequency counts starts after the first attempt in each delivery cycle. Processing time excludes human waits. A missing percentile means no samples.

`POST /api/v1/runs/{id}/retry` requires developer access and CSRF. It checks the error, retention state and remaining attempts under lock. It records the actor and preserves the existing attempt count. Exhaustion closes the job and investigation in the same transaction. Use the investigation detail to inspect the ledger before opening a fresh request. PostgreSQL rejects updates, deletes and truncation of the migrated effects table.

`GET /api/v1/updates` is an authenticated SSE stream. It monitors scoped investigation progress twice a second and emits `event: progress` (structured step count, latest tool, and LLM/pacing/DB timings without customer text or PII) alongside `data: refresh` invalidations. Clients reload authorized snapshots, including after reconnecting. The browser falls back to two-second polling during interruptions. The Operations view refreshes its metrics every five seconds.

## Optional Stripe sandbox reconciliation

1. Configure `STRIPE_TEST_KEY` with a sandbox key that can read refunds, preferably restricted. Set `STRIPE_WEBHOOK_SECRET` to the signing secret for this endpoint. Leave both blank to disable the integration.
2. Subscribe the sandbox endpoint `POST /api/v1/webhooks/stripe` to [refund events](https://docs.stripe.com/api/events/types) for `refund.created`, `refund.updated` and `refund.failed`.
3. Approve a simulated refund in the named demo workspace. Associate a separate Stripe test refund with that effect using metadata keys `resolveflow_effect_id` and `resolveflow_order_id`. Use the ledger amount in minor units and the same currency.
4. Inspect **Operations** or the run's `refund_checked` event. Results are `matched`, `pending`, `mismatch` or `failed`. Unlinked and guest effects are ignored.

The API uses Stripe's [signature verification](https://docs.stripe.com/webhooks/signature) on the unmodified request body, rejects live events, deduplicates recorded event IDs and [reads the current refund](https://docs.stripe.com/api/refunds/retrieve) before comparing it. A lookup failure returns HTTP 503 for redelivery. The integration never submits a payment, initiates a refund or changes a ledger entry.
