# Trace an order change

Submit a damaged-item request in the sandbox. Follow the request through [the API](API.md), [policy checks](POLICY.md) and [worker transaction](ARCHITECTURE.md).

1. Leave out a required detail. The workflow pauses for clarification.
2. Supply the detail and review the proposed action as a supervisor.
3. Reject it and check that the ledger stays unchanged. Repeat with a fresh request and approve it.
4. Compare the proposal with the resulting ledger entry. A retry must not create a second entry.

The sandbox simulates payments and shipments. A real integration would also need provider-side idempotency and reconciliation.
