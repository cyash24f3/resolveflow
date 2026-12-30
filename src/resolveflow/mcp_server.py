"""Read-only, scope-enforced MCP server for ResolveFlow order and policy tools."""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import ValidationError
from sqlalchemy import select

from resolveflow.domain.common import DomainError, Scope, instant
from resolveflow.domain.policy import applicable_policy, authorized_order, eligibility
from resolveflow.storage.db import sessions
from resolveflow.storage.models import LineItem, Order, Payment, Policy, Shipment, record, uid
from resolveflow.tools.contracts import OrderArgs, ResolutionArgs


def _observe(tool: str, data: dict[str, Any], observed_at: str | None = None) -> dict[str, Any]:
    return {
        "observation_id": f"OBS-{uid()}",
        "observed_at": observed_at or datetime.now(UTC).isoformat(),
        "tool": tool,
        "simulated": True,
        "data": data,
    }


def _validate_order_id(order_id: str) -> str:
    try:
        return OrderArgs(order_id=order_id).order_id
    except ValidationError as exc:
        raise ValueError("invalid_arguments: order_id must be 1..100 characters") from exc


def create_mcp_server(factory=None, scope: Scope | None = None) -> FastMCP:
    """Create a read-only MCP server bound to a single authorized workspace/customer scope."""
    session_factory = factory or sessions()
    active_scope = scope or Scope("mcp-operator", "operator", "demo", ("C-100",))

    mcp = FastMCP(
        name="resolveflow-order-policy",
        instructions=(
            "Read-only ResolveFlow sandbox tools for inspecting orders, shipment tracking, "
            "purchase-date policies, and deterministic resolution eligibility. "
            "Protected financial actions require human supervisor approval and are never exposed here."
        ),
    )

    @mcp.tool(
        name="list_orders",
        description="List fictional orders visible in the server's authorized workspace and customer scope.",
    )
    def list_orders() -> dict[str, Any]:
        with session_factory() as s:
            rows = list(
                s.scalars(
                    select(Order)
                    .where(
                        Order.workspace == active_scope.workspace,
                        Order.customer_id.in_(active_scope.customers),
                    )
                    .order_by(Order.id)
                )
            )
            items = [
                {
                    "id": o.id,
                    "customer_id": o.customer_id,
                    "product": o.product,
                    "currency": o.currency,
                    "paid_minor": o.paid_minor,
                    "refunded_minor": o.refunded_minor,
                    "quantity": o.quantity,
                    "replaced_qty": o.replaced_qty,
                    "shipped": o.shipped,
                    "delivered_at": o.delivered_at,
                    "cancelled": o.cancelled,
                    "revision": o.revision,
                }
                for o in rows
            ]
        return _observe(
            "list_orders",
            {"workspace": active_scope.workspace, "count": len(items), "orders": items},
        )

    @mcp.tool(
        name="get_order",
        description="Retrieve an authorized customer's order, line items, payment record, and revision.",
    )
    def get_order(order_id: str) -> dict[str, Any]:
        clean_id = _validate_order_id(order_id)
        try:
            with session_factory() as s:
                order = authorized_order(s, active_scope, clean_id)
                payment = s.scalar(select(Payment).where(Payment.order_id == order.id))
                if not payment:
                    raise DomainError("record_conflict", "Payment record is missing")
                payload = record(order) | {
                    "line_items": [
                        record(item)
                        for item in s.scalars(select(LineItem).where(LineItem.order_id == order.id))
                    ],
                    "payment": record(payment),
                }
            return _observe("get_order", payload)
        except DomainError as exc:
            raise ValueError(f"{exc.code}: {exc.message}") from exc

    @mcp.tool(
        name="get_tracking",
        description="Retrieve bounded shipment tracking observations for an authorized order.",
    )
    def get_tracking(order_id: str) -> dict[str, Any]:
        clean_id = _validate_order_id(order_id)
        try:
            with session_factory() as s:
                order = authorized_order(s, active_scope, clean_id)
                shipment = s.scalar(select(Shipment).where(Shipment.order_id == order.id))
                if not shipment:
                    raise DomainError("record_conflict", "Shipment record is missing")
                payload = {
                    "order_id": order.id,
                    "order_revision": order.revision,
                    "shipment_revision": shipment.revision,
                    "shipment_id": shipment.id,
                    "delivered_at": shipment.delivered_at,
                    "events": shipment.events,
                }
            return _observe("get_tracking", payload)
        except DomainError as exc:
            raise ValueError(f"{exc.code}: {exc.message}") from exc

    @mcp.tool(
        name="search_policy",
        description="Look up the purchase-date applicable immutable policy with rule IDs and SHA-256 source hash.",
    )
    def search_policy(order_id: str) -> dict[str, Any]:
        clean_id = _validate_order_id(order_id)
        try:
            with session_factory() as s:
                order = authorized_order(s, active_scope, clean_id)
                policy = applicable_policy(s, order)
                payload = {
                    **record(policy),
                    "date_rule": "order.purchased_at",
                    "order_id": order.id,
                    "order_revision": order.revision,
                }
            return _observe("search_policy", payload)
        except DomainError as exc:
            raise ValueError(f"{exc.code}: {exc.message}") from exc

    @mcp.tool(
        name="list_policies",
        description="List immutable policy versions applicable to the configured workspace.",
    )
    def list_policies() -> dict[str, Any]:
        with session_factory() as s:
            rows = [
                record(p)
                for p in s.scalars(select(Policy).order_by(Policy.effective_from))
                if active_scope.workspace.startswith("guest-") or p.id != "POL-GUEST"
            ]
        return _observe("list_policies", {"count": len(rows), "policies": rows})

    @mcp.tool(
        name="check_resolution_eligibility",
        description=(
            "Run deterministic policy eligibility checks for a proposed order resolution "
            "(refund, replacement, cancellation, or escalation). Read-only; never executes actions."
        ),
    )
    def check_resolution_eligibility(
        order_id: str,
        action: Literal["refund", "replacement", "cancellation", "escalation"],
        reason: Literal["damage", "delay", "cancellation", "ambiguous"],
        amount_minor: int = 0,
        quantity: int = 0,
        currency: str = "INR",
        damage_description: str | None = None,
        damage_reported_at: str | None = None,
        photo_reviewed: bool | None = None,
        observed_clock: str | None = None,
    ) -> dict[str, Any]:
        try:
            args = ResolutionArgs(
                order_id=order_id,
                action=action,
                reason=reason,
                amount_minor=amount_minor,
                quantity=quantity,
                currency=currency,
            )
            facts: dict[str, Any] = {}
            if damage_description is not None:
                facts["damage_description"] = damage_description
            if damage_reported_at is not None:
                facts["damage_reported_at"] = instant(damage_reported_at).isoformat()
            if photo_reviewed is not None:
                facts["photo_reviewed"] = photo_reviewed
            clock_iso = instant(observed_clock).isoformat() if observed_clock else None
            synthetic_run = SimpleNamespace(facts=facts, clock=clock_iso)
            with session_factory() as s:
                result = eligibility(s, active_scope, synthetic_run, args)
            return _observe("check_resolution_eligibility", result, observed_at=clock_iso)
        except ValidationError as exc:
            details = "; ".join(
                ".".join(str(part) for part in err["loc"]) + ": " + err["msg"]
                for err in exc.errors(include_input=False, include_context=False, include_url=False)
            )
            raise ValueError(f"invalid_arguments: {details[:400]}") from exc
        except DomainError as exc:
            raise ValueError(f"{exc.code}: {exc.message}") from exc

    @mcp.resource(
        "resolveflow://policies",
        name="policies",
        description="Immutable ResolveFlow sandbox policy catalog.",
        mime_type="application/json",
    )
    def policies_resource() -> str:
        return json.dumps(list_policies(), indent=2)

    @mcp.resource(
        "resolveflow://orders/{order_id}",
        name="order_record",
        description="Scoped ResolveFlow order, payment, and tracking snapshot.",
        mime_type="application/json",
    )
    def order_resource(order_id: str) -> str:
        order_obs = get_order(order_id)
        tracking_obs = get_tracking(order_id)
        policy_obs = search_policy(order_id)
        return json.dumps(
            {
                "simulated": True,
                "order": order_obs["data"],
                "tracking": tracking_obs["data"],
                "policy": policy_obs["data"],
            },
            indent=2,
        )

    return mcp


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run the read-only ResolveFlow MCP server for order and policy tools."
    )
    parser.add_argument("--workspace", default="demo")
    parser.add_argument(
        "--customers",
        default="C-100",
        help="Comma-separated authorized customer IDs (default: C-100)",
    )
    parser.add_argument("--actor", default="mcp-operator")
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http"],
        default="stdio",
    )
    args = parser.parse_args()
    customers = tuple(c.strip() for c in args.customers.split(",") if c.strip())
    if not customers:
        parser.error("Provide at least one customer ID via --customers")
    scope = Scope(args.actor, "operator", args.workspace, customers)
    server = create_mcp_server(scope=scope)
    server.run(transport=args.transport)


if __name__ == "__main__":
    main()
