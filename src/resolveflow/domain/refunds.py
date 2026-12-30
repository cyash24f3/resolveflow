"""Check Stripe sandbox refunds against committed demo effects. Never initiate a payment."""

import re

import httpx
import stripe
from sqlalchemy import or_, select, text

from resolveflow.domain.common import DomainError
from resolveflow.jobs.queue import event
from resolveflow.settings import get_settings
from resolveflow.storage.models import Effect, RefundCheck

REFUND_EVENTS = {"refund.created", "refund.updated", "refund.failed"}


def reconcile(factory, body: bytes, signature: str):
    cfg = get_settings()
    if not cfg.stripe_test_key or cfg.public_read_only:
        raise DomainError("not_found", "Sandbox integration disabled", 404)
    try:
        notice = stripe.Webhook.construct_event(
            body, signature, cfg.stripe_webhook_secret.get_secret_value(), tolerance=300
        )
        if notice.livemode is not False:
            raise ValueError("Live event")
        if notice.type not in REFUND_EVENTS:
            return {"result": "ignored"}
        refund_id = notice.data.object.id
        if not re.fullmatch(r"re_[a-zA-Z0-9]+", refund_id) or not re.fullmatch(
            r"evt_[a-zA-Z0-9]+", notice.id
        ):
            raise ValueError("Unexpected identifiers")
    except (stripe.SignatureVerificationError, ValueError, KeyError, AttributeError, TypeError):
        raise DomainError("invalid_arguments", "Invalid sandbox notification", 400) from None

    with factory() as s:
        if existing := s.get(RefundCheck, notice.id):
            return {"result": existing.result}
    # Fetch current state, since notifications can be delivered out of order.
    # No database connection or lock is held across the request.
    try:
        response = httpx.get(
            f"https://api.stripe.com/v1/refunds/{refund_id}",
            headers={"Authorization": "Bearer " + cfg.stripe_test_key.get_secret_value()},
            timeout=5,
            follow_redirects=False,
        )
        response.raise_for_status()
        refund = response.json()
        if (
            refund["object"] != "refund"
            or refund["id"] != refund_id
            or refund.get("livemode", False) is not False
        ):
            raise ValueError("Unexpected refund")
        metadata = refund.get("metadata") or {}
        effect_id = metadata.get("resolveflow_effect_id")
        if not isinstance(effect_id, str) or not effect_id:
            return {"result": "ignored"}
    except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError):
        raise DomainError("unavailable", "Sandbox refund lookup failed", 503) from None

    with factory.begin() as s:
        # Serialize competing deliveries for the same refund, including changed metadata.
        s.execute(
            text("SELECT pg_advisory_xact_lock(737812, hashtext(:refund))"), {"refund": refund_id}
        )
        if existing := s.get(RefundCheck, notice.id):
            return {"result": existing.result}
        effect = s.get(Effect, effect_id, with_for_update=True)
        if not effect or effect.workspace != "demo" or effect.action != "refund":
            return {"result": "ignored"}
        conflict = s.scalar(
            select(RefundCheck.event_id).where(
                RefundCheck.result.in_(("matched", "pending")),
                or_(
                    (RefundCheck.effect_id == effect_id) & (RefundCheck.refund_id != refund_id),
                    (RefundCheck.refund_id == refund_id) & (RefundCheck.effect_id != effect_id),
                ),
            )
        )
        if (
            conflict
            or refund.get("amount") != effect.amount_minor
            or refund.get("currency") != effect.currency.lower()
            or metadata.get("resolveflow_order_id") != effect.order_id
        ):
            result = "mismatch"
        else:
            result = {
                "succeeded": "matched",
                "pending": "pending",
                "requires_action": "pending",
            }.get(refund.get("status"), "failed")
        s.add(
            RefundCheck(event_id=notice.id, refund_id=refund_id, effect_id=effect.id, result=result)
        )
        event(s, effect.run_id, "refund_checked", {"effect_id": effect.id, "result": result})
        return {"result": result}
