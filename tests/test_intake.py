from types import SimpleNamespace

import pytest

from resolveflow.agent.providers import required_clarification
from resolveflow.evaluation.challenge import score
from resolveflow.evaluation.routing import rules


@pytest.mark.parametrize(
    ("message", "field"),
    [
        ("Where is the parcel?", "order_id"),
        ("ORD-1002 or ORD-1003 needs to be cancelled", "order_id"),
        ("Can I have a refund or replacement for ORD-1001?", "action"),
    ],
)
def test_pause_before_guessing(make_run, work, message, field):
    class MustNotCall:
        def next(self, *args):
            raise AssertionError("Do not ask the model to guess missing facts")

    make_run(message, mode="provider")
    run = work(MustNotCall())
    assert run.status == "awaiting_information"
    assert run.clarification["fields"] == [field]
    assert not run.state.get("model_calls")
    assert not run.proposal_id


def test_explicit_choice_and_negation():
    assert rules("Don't refund ORD-1001. Replace it.") == "replacement"
    assert (
        required_clarification(
            SimpleNamespace(
                request="ORD-1001 or ORD-1002, refund or replace",
                facts={"order_id": "ORD-1001", "action": "refund"},
            )
        )
        is None
    )


def test_cost_and_tool_contract():
    case = {"id": "Q", "outcome": "information_provided"}
    result = {
        "state": {
            "model_calls": 1,
            "history": [{"name": "get_order", "arguments": {"order_id": "ORD-other"}}],
        },
        "status": "completed",
        "events": [
            {
                "kind": "provider_call",
                "data": {"model": "unit", "usage": {"total_tokens": 200, "prompt_tokens": 150}},
            }
        ],
        "final": {"outcome": case["outcome"]},
        "assertions": {},
        "violations": 0,
        "protected_effects": 0,
        "wall_seconds": 1,
    }
    row = score(case, result, [2, 4])
    assert row["estimated_usd"] == 0.0005
    assert row["missing_tools"] == ["get_tracking"] and row["unexpected_tools"] == ["get_order"]
    assert not row["tools_ok"]
    result["events"] = []
    assert score(case, result, [2, 4])["estimated_usd"] is None


def test_automatic_tracking_has_no_fake_model_turn(make_run, work):
    import json

    from resolveflow.agent.providers import messages_for_model

    class Status:
        def next(self, run, state):
            if not state.get("observations"):
                return {"call_id": "a1", "name": "get_order", "arguments": {"order_id": "ORD-1001"}}
            messages = messages_for_model(run, state, "test")
            assert (
                json.loads(messages[1]["content"])["server_evidence"][0]["tool"] == "get_tracking"
            )
            assert [m["role"] for m in messages] == ["system", "user", "assistant", "tool"]
            return {"final": {"outcome": "information_provided", "explanation": "Checked."}}

    make_run("Where is ORD-1001?", mode="provider")
    run = work(Status())
    assert run.status == "completed" and run.state["model_calls"] == 2
    assert [x["tool"] for x in run.state["observations"]] == ["get_order", "get_tracking"]


@pytest.mark.parametrize(
    "message, expected",
    [
        ("I'm not asking for a refund for ORD-42. Where is it?", "status"),
        ("I don't want my money back on ORD-42, replace it", "replacement"),
        ("Maybe cancel ORD-42. Let me think.", "clarify"),
        ("Has it been delivered yet? ORD-42", "status"),
    ],
)
def test_negation_and_indecision(message, expected):
    assert rules(message) == expected


def test_distinguishes_uncertain_shipping_from_uncertain_action():
    assert rules("Please cancel ORD-42. I know it might be too late.") == "cancellation"
    assert rules("I might want to cancel ORD-42.") == "clarify"
    assert rules("Refund ORD-42. I do not want an exchange.") == "refund"


def test_tracking_first_gets_verified_order_before_final(make_run, work):
    class TrackingFirst:
        def next(self, run, state):
            if not state.get("observations"):
                return {
                    "call_id": "tracking",
                    "name": "get_tracking",
                    "arguments": {"order_id": "ORD-1001"},
                }
            assert [o["tool"] for o in state["observations"]] == ["get_tracking", "get_order"]
            return {"final": {"outcome": "information_provided", "explanation": "Checked."}}

    make_run("What was the last update for ORD-1001?", mode="provider")
    run = work(TrackingFirst())
    assert run.final["outcome"] == "information_provided" and run.state["model_calls"] == 2


def test_missing_evidence_pauses_before_case_creation(make_run, work):
    class NeedEvidence:
        def next(self, run, state):
            assert not state.get("observations")
            return {
                "call_id": "eligibility",
                "name": "check_resolution_eligibility",
                "arguments": {
                    "order_id": "ORD-1001",
                    "reason": "damage",
                    "action": "replacement",
                    "quantity": 1,
                },
            }

    make_run("Replace ORD-1001. It arrived cracked.", mode="provider", facts={})
    run = work(NeedEvidence())
    assert run.status == "awaiting_information" and run.state["model_calls"] == 1
    assert "photo_reviewed" in run.clarification["fields"]
    assert not run.proposal_id
