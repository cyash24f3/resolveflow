import hmac
import json
from types import SimpleNamespace

import httpx
import pytest
from pydantic import SecretStr

from resolveflow.jobs.notifications import deliver_one, schedule
from resolveflow.settings import get_settings
from resolveflow.storage.models import Receipt, now


def test_receipt_excludes_private_fields_and_guests(db, monkeypatch):
    factory, _, _ = db
    cfg = get_settings()
    monkeypatch.setattr(cfg, "receipt_url", "https://example.test/receipt")
    monkeypatch.setattr(cfg, "receipt_secret", SecretStr("s" * 32))
    sent = []

    def post(url, content, headers, **options):
        assert url == cfg.receipt_url and not options["follow_redirects"]
        signature = hmac.new(
            b"s" * 32, headers["X-RF-Timestamp"].encode() + b"." + content, "sha256"
        ).hexdigest()
        assert hmac.compare_digest(headers["X-RF-Signature"], signature)
        assert json.loads(content)["simulated"] and b"request" not in content
        sent.append(headers["Idempotency-Key"])
        return httpx.Response(503 if len(sent) == 1 else 201)

    pending = []
    stub = SimpleNamespace(add=pending.append, info={})
    row = {
        "effect_id": "test",
        "action": "refund",
        "simulated": True,
        "order_id": "ORD-1",
        "currency": "INR",
        "amount_minor": 99,
        "quantity": 0,
        "request": "private",
    }
    schedule(stub, "guest-one", row)
    assert not pending
    schedule(stub, "demo", row)
    with factory.begin() as s:
        s.add(pending[0])
    assert deliver_one(factory, post)
    assert not deliver_one(factory, post)
    with factory.begin() as s:
        item = s.get(Receipt, "test")
        assert item.state == "pending"
        item.available_at = now()
    assert deliver_one(factory, post) and not deliver_one(factory, post)
    assert sent == ["test", "test"]
    with factory() as s:
        assert s.get(Receipt, "test").state == "delivered"


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://example.test",
        "https://example.test/?token=value",
        "https://user:password@example.test",
    ],
)
def test_receipt_rejects_unsafe_targets(endpoint):
    from resolveflow.settings import Settings

    with pytest.raises(ValueError):
        Settings(receipt_url=endpoint, receipt_secret=SecretStr("s" * 32))
