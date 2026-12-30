from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from resolveflow.api import app as module
from resolveflow.settings import get_settings


@pytest.fixture
def client(db, monkeypatch):
    factory, _, _ = db
    monkeypatch.setattr(module, "sessions", lambda: factory)
    from resolveflow.api import auth as auth_module

    monkeypatch.setattr(auth_module, "sessions", lambda: factory)
    monkeypatch.setattr(get_settings(), "demo_mode", True)
    monkeypatch.setattr(get_settings(), "cookie_secure", False)
    with TestClient(module.app) as client:
        yield client


def auth(client, role="operator"):
    result = client.post("/api/v1/auth/demo/" + role)
    assert result.status_code == 200
    return {"X-CSRF-Token": result.json()["csrf"]}


def test_auth_public_csrf_trace_and_scope(client):
    assert client.get("/api/v1/runs").status_code == 401
    assert client.get("/api/v1/sample").json()["read_only"]
    headers = auth(client)
    body = {"customer_id": "C-100", "message": "ORD-1001 damaged", "idempotency_key": uuid4().hex}
    assert client.post("/api/v1/runs", json=body).status_code == 403
    first = client.post("/api/v1/runs", json=body, headers=headers)
    assert first.status_code == 201
    assert (
        client.post("/api/v1/runs", json=body, headers=headers).json()["id"] == first.json()["id"]
    )
    assert (
        client.post(
            "/api/v1/runs", json={**body, "message": "changed"}, headers=headers
        ).status_code
        == 409
    )
    assert client.get("/api/v1/runs/" + first.json()["id"] + "/trace").status_code == 403
    assert client.get("/api/v1/sandbox/orders/ORD-2001").status_code == 404
    assert client.get("/api/v1/sandbox/orders/ORD-9001").status_code == 404
    assert (
        client.post(
            "/api/v1/runs",
            json={**body, "customer_id": "C-900", "idempotency_key": uuid4().hex},
            headers=headers,
        ).status_code
        == 404
    )


def test_api_clarification_approval_integration(client, work):
    headers = auth(client)
    run = client.post(
        "/api/v1/runs",
        json={
            "customer_id": "C-100",
            "message": "My order arrived damaged. Please replace it.",
            "idempotency_key": uuid4().hex,
        },
        headers=headers,
    ).json()
    id_ = run["id"]
    work()
    facts = {"facts": {"order_id": "ORD-1001"}, "idempotency_key": uuid4().hex}
    assert (
        client.post(f"/api/v1/runs/{id_}/clarification", json=facts, headers=headers).status_code
        == 200
    )
    assert (
        client.post(f"/api/v1/runs/{id_}/clarification", json=facts, headers=headers).status_code
        == 200
    )
    work()
    assert (
        client.post(
            f"/api/v1/runs/{id_}/clarification",
            json={
                "facts": {
                    "damage_description": "crack",
                    "damage_reported_at": "2026-09-10T10:00:00Z",
                    "photo_reviewed": True,
                },
                "idempotency_key": uuid4().hex,
            },
            headers=headers,
        ).status_code
        == 200
    )
    work()
    detail = client.get(f"/api/v1/runs/{id_}").json()
    p = detail["proposal"]
    body = {
        "decision": "approve",
        "expected_revision": p["revision"],
        "expected_hash": p["payload_hash"],
    }
    assert (
        client.post(f"/api/v1/proposals/{p['id']}/decision", json=body, headers=headers).status_code
        == 403
    )
    headers = auth(client, "supervisor")
    assert (
        client.post(f"/api/v1/proposals/{p['id']}/decision", json=body, headers=headers).status_code
        == 200
    )
    work()
    assert client.get(f"/api/v1/runs/{id_}").json()["final"]["outcome"] == "resolved"
    assert len(client.get("/api/v1/sandbox").json()["effects"]) == 1


def test_public_mode_forbids_mutations(client, monkeypatch):
    headers = auth(client)
    monkeypatch.setattr(get_settings(), "public_read_only", True)
    assert (
        client.post(
            "/api/v1/runs",
            json={"customer_id": "C-100", "message": "ORD-1001", "idempotency_key": uuid4().hex},
            headers=headers,
        ).status_code
        == 403
    )
    assert client.post("/api/v1/auth/demo/developer").status_code == 403


def test_hosted_login_and_public_example(client, monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "demo_mode", False)
    monkeypatch.setattr(cfg, "remote_deployment", True)
    monkeypatch.setattr(cfg, "cookie_secure", True)
    html = client.get("/").text
    assert "HOSTED SANDBOX" in html
    assert 'data-login="supervisor"' not in html
    assert 'data-demo-mode="false"' in html
    assert "data-close-dialog" in html
    for role in ("operator", "supervisor", "developer"):
        assert client.post("/api/v1/auth/demo/" + role).status_code == 403
    assert client.get("/api/v1/sample").json()["read_only"]
    assert client.get("/api/v1/runs").status_code == 401
    monkeypatch.setattr(cfg, "operator_password", SecretStr("test-only-operator-password"))
    from resolveflow.api.security import password_hash
    from resolveflow.storage.models import Account

    with module.sessions().begin() as s:
        s.add(
            Account(
                username="operator",
                password_hash=password_hash("test-only-operator-password"),
                role="operator",
                workspace="demo",
                customers=["C-100"],
            )
        )
    login = client.post(
        "/api/v1/auth/login",
        json={"role": "operator", "password": "test-only-operator-password"},
    )
    assert login.status_code == 200
    cookie = login.headers["set-cookie"].lower()
    assert "secure" in cookie and "httponly" in cookie and "samesite=strict" in cookie


def test_request_to_worker_trace_and_bounded_queries(db, client, work, monkeypatch):
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from sqlalchemy import event

    from resolveflow.observability import tracing

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(tracing, "tracer", lambda: provider.get_tracer("test"))
    headers = auth(client)
    for _ in range(4):
        res = client.post(
            "/api/v1/runs",
            headers=headers,
            json={
                "customer_id": "C-100",
                "message": "Where is ORD-1001? private request",
                "idempotency_key": uuid4().hex,
                "mode": "baseline",
            },
        )
        assert res.status_code == 201
        run = work()
        assert run.status == "completed"
        spans = [
            s
            for s in exporter.get_finished_spans()
            if format(s.context.trace_id, "032x") == res.headers["X-Trace-ID"]
        ]
        assert {"POST /api/v1/runs", "job.process", "agent.decide", "agent.tool"} <= {
            s.name for s in spans
        }
        assert "private request" not in str([s.attributes for s in spans])
    engine = db.values[0].kw["bind"]
    queries = []

    def count(connection, cursor, statement, *args):
        queries.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    try:
        assert len(client.get("/api/v1/runs").json()["items"]) == 4
        assert len([q for q in queries if "FROM effects" in q]) == 1
    finally:
        event.remove(engine, "before_cursor_execute", count)


def test_explicit_rules_restart_preserves_original(db, client, work, monkeypatch):
    from resolveflow.domain.common import DomainError
    from resolveflow.storage.models import Run

    class Offline:
        def next(self, *args):
            raise DomainError("provider_unavailable", "Unavailable", 503)

    monkeypatch.setattr(get_settings(), "provider_enabled", True)
    headers = auth(client)
    body = {
        "mode": "provider",
        "customer_id": "C-100",
        "message": "Where is ORD-1001?",
        "idempotency_key": uuid4().hex,
    }
    response = client.post("/api/v1/runs", json=body, headers=headers)
    original = work(Offline())
    assert original.status == "failed" and original.id == response.json()["id"]
    path = f"/api/v1/runs/{original.id}/reinvestigate"
    payload = {"use_rules": True, "idempotency_key": uuid4().hex}
    restart = client.post(path, json=payload, headers=headers)
    assert restart.status_code == 201 and restart.json()["mode"] == "baseline"
    assert client.post(path, json=payload, headers=headers).json()["id"] == restart.json()["id"]
    assert (
        client.post(path, json={**payload, "use_rules": False}, headers=headers).status_code == 409
    )
    assert work().final["outcome"] == "information_provided"
    with db.values[0]() as session:
        assert session.get(Run, original.id).mode == "provider"


def test_concurrent_queue_admission(db, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from resolveflow.domain.common import DomainError, Scope

    factory = db.values[0]
    monkeypatch.setattr(module, "sessions", lambda: factory)
    monkeypatch.setattr(get_settings(), "max_pending_runs", 1)

    def submit(i):
        body = module.CreateRun(
            customer_id="C-100", message="Where is ORD-1001?", idempotency_key=f"key-test-{i}"
        )
        try:
            return module.create_run(body, Scope("operator", "operator", "demo", ("C-100",)))["id"]
        except DomainError as exc:
            assert exc.code == "rate_limited"
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        result = list(pool.map(submit, range(6)))
    assert sum(x is not None for x in result) == 1
    idx = next(i for i, x in enumerate(result) if x)
    assert submit(idx) == result[idx]


def test_quote_cannot_change_a_proposal_or_bypass_scope(client, make_run, work, monkeypatch):
    from resolveflow.domain.common import DomainError
    from resolveflow.domain.rates import reference_rates

    make_run("Please refund ORD-1001. The item arrived damaged.", mode="baseline")
    run = work()
    assert run.status == "awaiting_approval"
    url = f"/api/v1/proposals/{run.proposal_id}"
    assert client.get(url + "/estimate").status_code == 401
    auth(client)
    original = client.get(url).json()
    calls = []

    def quote(amount):
        calls.append(amount)
        return {"amount_minor": amount}

    monkeypatch.setattr(reference_rates, "estimate", quote)
    assert client.get(url + "/estimate").json() == {
        "amount_minor": original["payload"]["amount_minor"]
    }
    assert client.get("/api/v1/proposals/absent/estimate").status_code == 404
    assert len(calls) == 1

    def offline(amount):
        raise DomainError("rates_unavailable", "Unavailable", 503)

    monkeypatch.setattr(reference_rates, "estimate", offline)
    assert client.get(url + "/estimate").status_code == 503
    assert client.get(url).json() == original
