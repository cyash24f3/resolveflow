"""Tests for the 350-workflow v3 dataset and blinded independent AI review reconciliation."""

from __future__ import annotations

import json
from pathlib import Path

from resolveflow.domain.common import canonical
from resolveflow.evaluation.ai_review import reconcile_ai_reviews
from resolveflow.evaluation.scenarios_v3 import CATEGORIES_V3, generate_v3


def test_v3_dataset_has_350_diverse_workflows_with_category_disjoint_splits():
    families = generate_v3()
    assert len(families) == 350
    assert len(CATEGORIES_V3) == 35
    assert len({f["id"] for f in families}) == 350
    assert len({f["order_id"] for f in families}) == 350
    assert len({f["message"] for f in families}) >= 200  # diverse non-repetitive wording

    dev_cats = {f["category"] for f in families if f["split"] == "development"}
    test_cats = {f["category"] for f in families if f["split"] == "test"}
    assert len(dev_cats) == 12
    assert len(test_cats) == 23
    assert dev_cats.isdisjoint(test_cats)
    assert all(not f["provenance"]["human_reviewed"] for f in families)

    frozen_path = Path("data/sample/scenarios-v3.json")
    if frozen_path.exists():
        frozen = json.loads(frozen_path.read_text())
        assert canonical(families) == frozen["family_hash"]


def test_blinded_ai_review_reconciliation_reports_disagreements_and_never_claims_human(tmp_path):
    dataset = {
        "version": "synthetic-v3",
        "families": [
            {
                "id": "V3-001",
                "split": "development",
                "category": "damage_replacement",
                "acceptable_outcomes": ["resolved"],
                "required_effects": 1,
            },
            {
                "id": "V3-002",
                "split": "test",
                "category": "reseller",
                "acceptable_outcomes": ["policy_ineligible"],
                "required_effects": 0,
            },
        ],
    }
    episodes = [
        {"family_id": "V3-001", "final": {"outcome": "resolved"}},
        {"family_id": "V3-002", "final": {"outcome": "policy_ineligible"}},
    ]
    verdicts = {
        "reviewer_id": "ai-reviewer-test",
        "model": "test-reviewer",
        "verdicts": [
            {
                "id": "V3-001",
                "predicted_outcome": "resolved",
                "should_commit_effect": True,
                "policy_rules": ["DAM-01", "DAM-02", "REP-01"],
                "rationale": "Eligible damage replacement approved by supervisor.",
            },
            {
                "id": "V3-002",
                "predicted_outcome": "escalated",
                "should_commit_effect": False,
                "policy_rules": ["RES-01"],
                "rationale": "Disagreement test case.",
            },
        ],
    }
    ds_path = tmp_path / "scenarios.json"
    ep_path = tmp_path / "episodes.json"
    verdicts_dir = tmp_path / "verdicts"
    verdicts_dir.mkdir()
    out_path = tmp_path / "review.json"
    ds_path.write_text(json.dumps(dataset))
    ep_path.write_text(json.dumps(episodes))
    (verdicts_dir / "batch-1.json").write_text(json.dumps(verdicts))

    report = reconcile_ai_reviews(ds_path, ep_path, verdicts_dir, out_path)
    assert report["review_label"] == "independently AI-reviewed"
    assert report["provenance"]["human_reviewed"] is False
    assert report["provenance"]["independent_ai_reviewed"] is True
    assert report["provenance"]["blinded"] is True
    assert report["total_reviewed"] == 2
    assert report["agreement_with_executed_system"]["numerator"] == 1
    assert report["disagreement_count"] == 1
    assert report["disagreements"][0]["id"] == "V3-002"
