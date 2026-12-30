"""Tests for the model routing and deterministic fallback benchmark harness."""

from __future__ import annotations

from resolveflow.evaluation.routing_benchmark import (
    evaluate_rules_routing,
    run_benchmark,
)


def test_rules_routing_benchmark_covers_all_frozen_sets():
    result = evaluate_rules_routing()
    assert result["combined"]["count"] == 152
    assert set(result["datasets"]) == {"development_12", "holdout_20", "frozen_120"}
    assert result["datasets"]["frozen_120"]["count"] == 120
    assert result["datasets"]["holdout_20"]["count"] == 20
    assert result["datasets"]["development_12"]["count"] == 12


def test_routing_and_fallback_benchmark_passes_all_fault_scenarios(tmp_path):
    output = tmp_path / "routing-fallback.json"
    report = run_benchmark(output)
    assert output.exists()
    fm = report["fallback_matrix"]
    assert fm["total"] == 10
    assert fm["passed"] == 10
    assert fm["failover_scenarios_passed"] == 4
    assert fm["zero_policy_violations"] is True
    by_name = {row["scenario"]: row for row in fm["rows"]}
    assert by_name["primary_429_daily_quota"]["fallback_used"] is True
    assert by_name["intake_gate_before_model"]["model_calls"] == 0
    assert by_name["all_models_down"]["observed_outcome"] == "provider_unavailable"
    assert by_name["malformed_once_then_repair"]["observed_outcome"] == "information_provided"
