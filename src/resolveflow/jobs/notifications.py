"""Deliver sandbox receipt notifications. Recipients deduplicate by effect ID."""

import hashlib
import hmac
import json
import time
from datetime import timedelta
from uuid import uuid4

import httpx
from sqlalchemy import select

from resolveflow.observability.tracing import span
from resolveflow.settings import get_settings
from resolveflow.storage.models import Receipt, now

MAX_ATTEMPTS = 5


def schedule(session, workspace, result):
    # Guest demos and benchmarks cannot contact external business systems.
    if workspace != "demo" or not get_settings().receipt_url:
        return
    if session.info.get("isolated_evaluation"):
        return
    session.add(
        Receipt(
            id=result["effect_id"],
            payload={
                key: result[key]
                for key in (
                    "effect_id",
                    "action",
                    "simulated",
                    "order_id",
                    "currency",
                    "amount_minor",
                    "quantity",
                )
            },
        )
    )


def deliver_one(factory, post=httpx.post):
    cfg = get_settings()
    if not cfg.receipt_url:
        return False
    owner = str(uuid4())
    with factory.begin() as session:
        item = session.scalar(
            select(Receipt)
            .where(Receipt.state == "pending", Receipt.available_at <= now())
            .order_by(Receipt.available_at)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if not item:
            return False
        if item.attempts >= MAX_ATTEMPTS:
            item.state = "failed"
            return True
        item.attempts += 1
        item.available_at = now() + timedelta(seconds=60)
        item.owner = owner
        key = item.id
        payload = json.dumps(item.payload, sort_keys=True, separators=(",", ":")).encode()
    # Do not hold SQL locks across network I/O. Never follow a redirect.
    stamp = str(int(time.time()))
    signature = hmac.new(
        cfg.receipt_secret.get_secret_value().encode(),
        stamp.encode() + b"." + payload,
        hashlib.sha256,
    ).hexdigest()
    with span("receipt.send") as current:
        try:
            response = post(
                cfg.receipt_url,
                content=payload,
                headers={
                    "Content-Type": "application/json",
                    "Idempotency-Key": key,
                    "X-RF-Timestamp": stamp,
                    "X-RF-Signature": signature,
                },
                timeout=5,
                follow_redirects=False,
            )
            status = response.status_code
        except httpx.HTTPError:
            status = 0
        current.set_attribute("http.response.status_code", status)
    with factory.begin() as session:
        item = session.get(Receipt, key, with_for_update=True)
        if item and item.owner == owner:
            item.owner = None
            item.last_status = status
            if 200 <= status < 300:
                item.state = "delivered"
            elif item.attempts >= MAX_ATTEMPTS or (0 < status < 500 and status not in (408, 429)):
                item.state = "failed"
            else:
                item.available_at = now() + timedelta(seconds=5 * 2**item.attempts)
    return True
