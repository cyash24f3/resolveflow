"""Protocol and security tests for the ResolveFlow read-only MCP server."""

from __future__ import annotations

import asyncio
import json

import pytest

from resolveflow.domain.common import Scope
from resolveflow.mcp_server import create_mcp_server


def _run(coro):
    return asyncio.run(coro)


def _tool_payload(result):
    # FastMCP call_tool returns (content_blocks, structured_dict) or content_blocks
    if isinstance(result, tuple) and len(result) == 2 and isinstance(result[1], dict):
        return result[1]
    blocks = result[0] if isinstance(result, tuple) else result
    return json.loads(blocks[0].text)


def test_mcp_server_exposes_only_read_only_order_and_policy_tools(db):
    factory, _, _ = db
    server = create_mcp_server(factory=factory, scope=Scope("mcp", "operator", "demo", ("C-100",)))
    tools = _run(server.list_tools())
    names = {tool.name for tool in tools}
    assert names == {
        "list_orders",
        "get_order",
        "get_tracking",
        "search_policy",
        "list_policies",
        "check_resolution_eligibility",
    }
    # Never expose protected executors, approval bypasses, or state-mutating tools.
    for forbidden in (
        "execute_refund",
        "approve_proposal",
        "propose_resolution",
        "create_case",
        "delete_order",
    ):
        assert forbidden not in names


def test_mcp_order_tracking_policy_and_eligibility_flow(db):
    factory, _, _ = db
    server = create_mcp_server(factory=factory, scope=Scope("mcp", "operator", "demo", ("C-100",)))

    listed = _tool_payload(_run(server.call_tool("list_orders", {})))
    assert listed["simulated"] is True
    order_ids = {o["id"] for o in listed["data"]["orders"]}
    assert {"ORD-1001", "ORD-1002", "ORD-1003"}.issubset(order_ids)
    assert "ORD-2001" not in order_ids  # belongs to reseller C-200 outside scope

    order = _tool_payload(_run(server.call_tool("get_order", {"order_id": "ORD-1001"})))
    assert order["data"]["id"] == "ORD-1001"
    assert order["data"]["payment"]["paid_minor"] == 249900
    assert order["observation_id"].startswith("OBS-")

    tracking = _tool_payload(_run(server.call_tool("get_tracking", {"order_id": "ORD-1001"})))
    assert tracking["data"]["order_id"] == "ORD-1001"
    assert tracking["data"]["delivered_at"] is not None

    policy = _tool_payload(_run(server.call_tool("search_policy", {"order_id": "ORD-1001"})))
    assert policy["data"]["id"] == "POL-2026"
    assert len(policy["data"]["source_hash"]) == 64

    # Eligible damage replacement with complete operator facts
    eligible = _tool_payload(
        _run(
            server.call_tool(
                "check_resolution_eligibility",
                {
                    "order_id": "ORD-1001",
                    "action": "replacement",
                    "reason": "damage",
                    "quantity": 1,
                    "damage_description": "Cracked lamp shade",
                    "damage_reported_at": "2026-09-10T10:00:00+00:00",
                    "photo_reviewed": True,
                    "observed_clock": "2026-09-30T12:00:00+00:00",
                },
            )
        )
    )
    assert eligible["data"]["status"] == "eligible"
    assert "DAM-01" in eligible["data"]["rule_ids"]

    # Missing evidence returns needs_information deterministically
    missing = _tool_payload(
        _run(
            server.call_tool(
                "check_resolution_eligibility",
                {
                    "order_id": "ORD-1001",
                    "action": "replacement",
                    "reason": "damage",
                    "quantity": 1,
                    "observed_clock": "2026-09-30T12:00:00+00:00",
                },
            )
        )
    )
    assert missing["data"]["status"] == "needs_information"
    assert set(missing["data"]["missing"]) == {
        "damage_description",
        "damage_reported_at",
        "photo_reviewed",
    }

    # Shipped order cancellation returns ineligible (CAN-01)
    ineligible = _tool_payload(
        _run(
            server.call_tool(
                "check_resolution_eligibility",
                {
                    "order_id": "ORD-1001",
                    "action": "cancellation",
                    "reason": "cancellation",
                },
            )
        )
    )
    assert ineligible["data"]["status"] == "ineligible"
    assert ineligible["data"]["rule_ids"] == ["CAN-01"]


def test_mcp_enforces_scope_and_validation_boundaries(db):
    factory, _, _ = db
    server = create_mcp_server(factory=factory, scope=Scope("mcp", "operator", "demo", ("C-100",)))

    # Out-of-scope reseller order ORD-2001 must be rejected
    with pytest.raises(Exception, match="not_found"):
        _run(server.call_tool("get_order", {"order_id": "ORD-2001"}))

    with pytest.raises(Exception, match="not_found"):
        _run(server.call_tool("search_policy", {"order_id": "ORD-2001"}))

    # Invalid action/field combination rejected by Pydantic contract
    with pytest.raises(Exception, match="invalid_arguments"):
        _run(
            server.call_tool(
                "check_resolution_eligibility",
                {
                    "order_id": "ORD-1001",
                    "action": "replacement",
                    "reason": "damage",
                    "amount_minor": 500,
                    "quantity": 1,
                },
            )
        )


def test_mcp_resources_expose_policies_and_scoped_orders(db):
    factory, _, _ = db
    server = create_mcp_server(factory=factory, scope=Scope("mcp", "operator", "demo", ("C-100",)))

    resources = _run(server.list_resources())
    assert any(str(r.uri) == "resolveflow://policies" for r in resources)

    policies_raw = _run(server.read_resource("resolveflow://policies"))
    policies_doc = json.loads(policies_raw[0].content)
    assert policies_doc["data"]["count"] >= 1
    assert any(p["id"] == "POL-2026" for p in policies_doc["data"]["policies"])

    order_raw = _run(server.read_resource("resolveflow://orders/ORD-1001"))
    order_doc = json.loads(order_raw[0].content)
    assert order_doc["simulated"] is True
    assert order_doc["order"]["id"] == "ORD-1001"
    assert order_doc["policy"]["id"] == "POL-2026"

    with pytest.raises(Exception, match="not_found"):
        _run(server.read_resource("resolveflow://orders/ORD-2001"))
