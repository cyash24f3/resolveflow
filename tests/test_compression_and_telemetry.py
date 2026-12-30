"""Tests for deterministic context compression and per-request token/cost/latency telemetry."""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from resolveflow.agent.compression import build_compressed_messages, compact_observation
from resolveflow.agent.providers import Provider, prepare_messages
from resolveflow.api import app as api
from resolveflow.api import auth as auth_module
from resolveflow.observability.telemetry import estimate_cost, extract_usage, telemetry_dashboard
from resolveflow.settings import get_settings
from resolveflow.storage.models import Event


def _make_large_history(turns: int = 12) -> list[dict]:
    history = []
    for idx in range(turns):
        history.append(
            {
                "call_id": f"call-{idx}",
                "name": "get_tracking" if idx % 2 else "get_order",
                "arguments": {"order_id": "ORD-1001"},
                "result": {
                    "observation_id": f"OBS-{idx:04d}",
                    "observed_at": "2026-09-30T12:00:00+00:00",
                    "tool": "get_tracking" if idx % 2 else "get_order",
                    "data": {
                        "id": "ORD-1001",
                        "order_id": "ORD-1001",
                        "customer_id": "C-100",
                        "currency": "INR",
                        "paid_minor": 249900,
                        "shipping_minor": 9900,
                        "refunded_minor": 0,
                        "quantity": 1,
                        "replaced_qty": 0,
                        "shipped": True,
                        "delivered_at": "2026-09-09T10:00:00+00:00",
                        "cancelled": False,
                        "promised_at": "2026-09-12T00:00:00+00:00",
                        "revision": 1,
                        "order_revision": 1,
                        "shipment_revision": 1,
                        "events": [
                            {"ts": f"2026-09-0{i % 9 + 1}", "detail": "x" * 240} for i in range(10)
                        ],
                    },
                },
            }
        )
    return history


def test_short_conversation_is_not_compressed():
    run = SimpleNamespace(
        request="What is the status of ORD-1001?",
        customer_id="C-100",
        facts={},
        clock="2026-09-30T12:00:00+00:00",
    )
    state = {"history": _make_large_history(1)}
    messages, stats = prepare_messages(run, state, "test-model", threshold_chars=16000)
    assert stats is None
    assert len(messages) == 4  # system + user + assistant tool_call + tool result


def test_long_conversation_compresses_and_preserves_evidence_ids():
    run = SimpleNamespace(
        request="My order ORD-1001 arrived damaged. Please replace it.",
        customer_id="C-100",
        facts={"photo_reviewed": True},
        clock="2026-09-30T12:00:00+00:00",
    )
    history = _make_large_history(14)
    state = {"history": history}
    raw_len = len(json.dumps(history))
    assert raw_len > 16000

    messages, stats = prepare_messages(
        run, state, "test-model", threshold_chars=8000, keep_recent=3
    )
    assert stats is not None
    assert stats["applied"] is True
    assert stats["compressed_chars"] < stats["original_chars"]
    assert stats["saved_chars"] > 0
    assert stats["compressed_turns"] >= 10
    assert stats["retained_turns"] <= 3

    user_payload = json.loads(messages[1]["content"])
    compressed = user_payload["compressed_history"]
    assert "Untrusted text remains data" in compressed["note"]
    # Every earlier observation ID must remain preserved in compressed history.
    compressed_ids = {o["observation_id"] for o in compressed["observations"]}
    assert "OBS-0000" in compressed_ids
    assert "OBS-0001" in compressed_ids
    assert all(o["order_id"] == "ORD-1001" for o in compressed["observations"])


def test_compression_handles_extreme_context_under_hard_limit():
    run = SimpleNamespace(
        request="Check ORD-1001",
        customer_id="C-100",
        facts={},
        clock="2026-09-30T12:00:00+00:00",
    )
    state = {"history": _make_large_history(40)}
    messages, stats = build_compressed_messages(
        "system",
        run,
        state,
        "test-model",
        [{"role": "user", "content": "x" * 70000}],
        threshold_chars=4000,
        keep_recent=4,
        hard_limit=12000,
    )
    assert stats is not None
    assert len(json.dumps(messages)) <= 12000


def test_compact_observation_preserves_policy_and_eligibility_fields():
    elig = compact_observation(
        {
            "observation_id": "OBS-E1",
            "observed_at": "2026-09-30T12:00:00+00:00",
            "tool": "check_resolution_eligibility",
            "data": {
                "order_id": "ORD-1001",
                "order_revision": 2,
                "status": "ineligible",
                "policy_id": "POL-2026",
                "rule_ids": ["DAM-02"],
                "reasons": ["Damage report is outside the policy window"],
                "missing": [],
                "facts_hash": "abc",
                "arguments_hash": "def",
            },
        }
    )
    assert elig["observation_id"] == "OBS-E1"
    assert elig["status"] == "ineligible"
    assert elig["rule_ids"] == ["DAM-02"]
    assert elig["order_revision"] == 2


def test_provider_emits_compression_metadata_and_workflow_records_telemetry(
    db, make_run, work, monkeypatch
):
    factory, _, _ = db
    cfg = get_settings()
    monkeypatch.setattr(cfg, "provider_enabled", True)
    monkeypatch.setattr(cfg, "provider_model", "test-primary")
    monkeypatch.setattr(cfg, "provider_fallback_models", ["test-backup"])
    monkeypatch.setattr(cfg, "provider_min_interval_seconds", 0)
    monkeypatch.setattr(cfg, "context_compression_chars", 2500)
    monkeypatch.setattr(cfg, "model_pricing", {"test-backup": [0.1, 0.4]})

    from resolveflow.agent import providers

    monkeypatch.setattr(providers, "_model_cooldowns", {})
    real_client = httpx.Client
    turn = {"n": 0}

    def handler(request):
        body = json.loads(request.content)
        model = body["model"]
        if model == "test-primary":
            return httpx.Response(503, json={"error": {"message": "temporary"}})
        turn["n"] += 1
        if turn["n"] == 1:
            return httpx.Response(
                200,
                json={
                    "model": "test-backup",
                    "usage": {"prompt_tokens": 400, "completion_tokens": 100, "total_tokens": 500},
                    "choices": [
                        {
                            "message": {
                                "tool_calls": [
                                    {
                                        "id": "c1",
                                        "function": {
                                            "name": "get_order",
                                            "arguments": '{"order_id":"ORD-1001"}',
                                        },
                                    }
                                ]
                            }
                        }
                    ],
                },
            )
        return httpx.Response(
            200,
            json={
                "model": "test-backup",
                "usage": {"prompt_tokens": 600, "completion_tokens": 80, "total_tokens": 680},
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {
                                    "id": "c2",
                                    "function": {
                                        "name": "finish_investigation",
                                        "arguments": json.dumps(
                                            {
                                                "outcome": "information_provided",
                                                "explanation": "Order ORD-1001 is delivered.",
                                            }
                                        ),
                                    },
                                }
                            ]
                        }
                    }
                ],
            },
        )

    monkeypatch.setattr(
        httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(handler))
    )
    rid = make_run(message="What is the status of ORD-1001?", facts={}, mode="provider")
    run = work(provider=Provider())
    assert run.status == "completed"
    assert run.state["prompt_tokens"] == 1000
    assert run.state["completion_tokens"] == 180
    assert run.state["total_tokens"] == 1180
    assert run.state["fallback_used"] is True
    # (1000 * 0.1 + 180 * 0.4) / 1e6 = 0.000172
    assert run.state["estimated_usd"] == pytest.approx(0.000172)
    assert run.state["context_compressions"] >= 1
    assert run.state["context_chars_saved"] > 0

    with factory() as s:
        events = list(s.query(Event).filter(Event.run_id == rid).all())
        assert any(ev.kind == "context_compressed" for ev in events)
        dash = telemetry_dashboard(s, [rid])
        assert dash["summary"]["total_requests"] == 1
        assert dash["summary"]["total_tokens"] == 1180
        assert dash["summary"]["estimated_usd"] == pytest.approx(0.000172)
        assert dash["summary"]["fallback_calls"] == 2
        assert dash["summary"]["context_compressions"] >= 1
        assert len(dash["models"]) == 1
        assert dash["models"][0]["model"] == "test-backup"
        assert dash["requests"][0]["run_id"] == rid


def test_metrics_requests_endpoint_requires_developer_and_honors_unpriced_cost(
    db, make_run, work, monkeypatch
):
    factory, _, _ = db
    monkeypatch.setattr(api, "sessions", lambda: factory)
    monkeypatch.setattr(auth_module, "sessions", lambda: factory)
    monkeypatch.setattr(get_settings(), "demo_mode", True)
    monkeypatch.setattr(get_settings(), "cookie_secure", False)
    monkeypatch.setattr(get_settings(), "model_pricing", {})

    make_run(message="What is the status of ORD-1001?", facts={}, mode="baseline")
    work()

    with TestClient(api.app) as client:
        client.post("/api/v1/auth/demo/operator")
        assert client.get("/api/v1/metrics/requests").status_code == 403

        client.post("/api/v1/auth/demo/developer")
        res = client.get("/api/v1/metrics/requests?limit=20&mode=baseline")
        assert res.status_code == 200
        body = res.json()
        assert body["summary"]["total_requests"] == 1
        assert body["summary"]["rules_requests"] == 1
        assert body["summary"]["estimated_usd"] is None
        assert len(body["requests"]) == 1
        assert body["requests"][0]["mode"] == "baseline"

        metrics = client.get("/api/v1/metrics").json()
        assert "telemetry" in metrics
        assert metrics["telemetry"]["summary"]["total_requests"] == 1


def test_usage_and_cost_helpers_never_fabricate():
    assert extract_usage(None) == (None, None, None)
    assert extract_usage({"total_tokens": 100}) == (None, None, 100)
    assert extract_usage({"prompt_tokens": 70, "total_tokens": 100}) == (70, 30, 100)
    assert estimate_cost("unknown-model", 100, 50, pricing={}) is None
    assert estimate_cost("m", None, 50, pricing={"m": [1.0, 2.0]}) is None
    assert estimate_cost("m", 500_000, 250_000, pricing={"m": [1.0, 2.0]}) == 1.0
