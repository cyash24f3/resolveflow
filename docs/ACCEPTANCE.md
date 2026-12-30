# Release checks

[CI runs](https://github.com/cyash24f3/resolveflow/actions) · [Benchmarks](RESULTS.md)

1. Run formatting, lint, type and JavaScript syntax checks, followed by the PostgreSQL tests.
2. Check migrations on a disposable database. Confirm that jobs and orders survive the upgrade.
3. Run the [rules suite](evidence/evaluation-v2.json) and [worker recovery test](evidence/recovery.json).
4. Deploy the checked commit. Verify health, readiness and the configured model.
5. Open the public sandbox with two guest sessions. Approve one request and reject another. Confirm one ledger entry for approval, zero for rejection and no cross-visitor access.

Run `uv run python scripts/public_smoke.py --base-url https://resolveflow-wojr.onrender.com` for the browser checks. Add `--mode provider` to exercise Google AI Studio. The browser report records the model that answered.

For a small hosted latency check, run `uv run python scripts/read_sample.py --base-url https://resolveflow-wojr.onrender.com`. This opens one new guest workspace and times 20 sequential history reads. It measures client round trips on a warm session. Performance under concurrency needs a separate load test.
