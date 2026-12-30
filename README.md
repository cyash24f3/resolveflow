# ResolveFlow

Investigate a fictional order, request missing details and approve or reject a refund, cancellation or replacement. The worker checks the order again before recording any change. PostgreSQL checkpoints let interrupted jobs resume without repeating a completed action.

[Try the sandbox](https://resolveflow-wojr.onrender.com/) · [Benchmarks](https://resolveflow-wojr.onrender.com/#benchmarks) · [Test results](docs/RESULTS.md) · [API](docs/API.md) · [Architecture](docs/ARCHITECTURE.md)

![ResolveFlow supervisor proposal review and evidence trail](docs/evidence/hero.png)

## Run locally

Use uv and Docker Compose. Bootstrap creates local credentials in `.env`.

```sh
uv sync --frozen
uv run python scripts/bootstrap.py
docker compose up -d --build
```

Open [localhost:8090](http://localhost:8090). Start a damaged-item case, then switch to the supervisor view to review the proposal. Payments and shipments are simulated.

[Policy](docs/POLICY.md) · [Evaluation](docs/EVALUATION.md) · [Deployment](docs/DEPLOYMENT.md)
