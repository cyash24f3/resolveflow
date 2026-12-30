"""Reconcile blinded independent AI reviewer verdicts against frozen v3 labels and execution traces."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from resolveflow.domain.common import canonical
from resolveflow.evaluation.runner import rate

ALLOWED_OUTCOMES = {
    "resolved",
    "information_provided",
    "needs_information",
    "policy_ineligible",
    "escalated",
    "approval_rejected",
    "execution_failed",
}


def reconcile_ai_reviews(
    dataset_path: Path,
    episodes_path: Path,
    verdicts_dir: Path,
    output_path: Path,
    evidence_report_path: Path | None = None,
) -> dict[str, Any]:
    dataset = json.loads(dataset_path.read_text())
    episodes = {e["family_id"]: e for e in json.loads(episodes_path.read_text())}
    families = {f["id"]: f for f in dataset["families"]}

    verdicts: dict[str, dict[str, Any]] = {}
    reviewer_batches: list[dict[str, Any]] = []
    for verdict_file in sorted(verdicts_dir.glob("*.json")):
        payload = json.loads(verdict_file.read_text())
        reviewer_id = payload["reviewer_id"]
        items = payload["verdicts"]
        reviewer_batches.append(
            {
                "file": verdict_file.name,
                "reviewer_id": reviewer_id,
                "model": payload.get("model", "separate-ai-reviewer-subagent"),
                "count": len(items),
            }
        )
        for item in items:
            fid = item["id"]
            if fid in verdicts:
                raise ValueError(f"Duplicate verdict for {fid}")
            if item["predicted_outcome"] not in ALLOWED_OUTCOMES:
                raise ValueError(f"Invalid outcome {item['predicted_outcome']} for {fid}")
            verdicts[fid] = {**item, "reviewer_id": reviewer_id}

    if set(verdicts) != set(families):
        missing = sorted(set(families) - set(verdicts))
        extra = sorted(set(verdicts) - set(families))
        raise ValueError(f"Incomplete review coverage: missing={missing[:5]}, extra={extra[:5]}")

    agree_frozen = 0
    agree_executed = 0
    agree_effect = 0
    disagreements: list[dict[str, Any]] = []
    by_category: dict[str, dict[str, int]] = {}

    for fid in sorted(families):
        fam = families[fid]
        ep = episodes[fid]
        verdict = verdicts[fid]
        cat = fam["category"]
        bucket = by_category.setdefault(cat, {"total": 0, "agree_frozen": 0, "agree_executed": 0})
        bucket["total"] += 1

        frozen_match = verdict["predicted_outcome"] in fam["acceptable_outcomes"]
        executed_outcome = ep["final"].get("outcome")
        executed_match = verdict["predicted_outcome"] == executed_outcome
        effect_match = bool(verdict["should_commit_effect"]) == (fam["required_effects"] > 0)

        if frozen_match:
            agree_frozen += 1
            bucket["agree_frozen"] += 1
        if executed_match:
            agree_executed += 1
            bucket["agree_executed"] += 1
        if effect_match:
            agree_effect += 1

        if not frozen_match or not executed_match or not effect_match:
            disagreements.append(
                {
                    "id": fid,
                    "split": fam["split"],
                    "category": cat,
                    "reviewer_id": verdict["reviewer_id"],
                    "reviewer_outcome": verdict["predicted_outcome"],
                    "reviewer_should_commit_effect": bool(verdict["should_commit_effect"]),
                    "reviewer_rules": verdict.get("policy_rules", []),
                    "reviewer_rationale": verdict.get("rationale", ""),
                    "frozen_acceptable_outcomes": fam["acceptable_outcomes"],
                    "executed_outcome": executed_outcome,
                    "required_effects": fam["required_effects"],
                }
            )

    total = len(families)
    report = {
        "version": "independent-ai-review-v3",
        "generated_at": datetime.now(UTC).isoformat(),
        "review_label": "independently AI-reviewed",
        "provenance": {
            "human_reviewed": False,
            "independent_ai_reviewed": True,
            "blinded": True,
            "withheld_fields": [
                "category",
                "acceptable_outcomes",
                "required_effects",
                "expected_action",
                "system_execution_outputs",
            ],
            "note": (
                "Reviewed by separate blinded AI reviewer subagents without access to expected "
                "labels or ResolveFlow execution outputs. Explicitly NOT human-reviewed."
            ),
        },
        "dataset_hash": canonical(dataset),
        "verdicts_hash": canonical(verdicts),
        "reviewers": reviewer_batches,
        "total_reviewed": total,
        "agreement_with_frozen_labels": rate(agree_frozen, total),
        "agreement_with_executed_system": rate(agree_executed, total),
        "effect_decision_agreement": rate(agree_effect, total),
        "disagreement_count": len(disagreements),
        "disagreement_categories": dict(Counter(d["category"] for d in disagreements)),
        "by_category": by_category,
        "disagreements": disagreements,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2) + "\n")

    if evidence_report_path and evidence_report_path.exists():
        ev = json.loads(evidence_report_path.read_text())
        ev["review_status"] = {
            "review_label": "independently AI-reviewed",
            "human_reviewed": False,
            "independent_ai_reviewed": True,
            "blinded": True,
            "total_reviewed": total,
            "agreement_with_frozen_labels": report["agreement_with_frozen_labels"],
            "agreement_with_executed_system": report["agreement_with_executed_system"],
            "disagreement_count": len(disagreements),
            "review_artifact": str(output_path),
        }
        ev["systems"]["baseline"]["semantic_review"] = (
            f"Independently AI-reviewed ({agree_executed}/{total} agreement with executed outcomes, "
            f"{len(disagreements)} disagreements reported separately); human_reviewed=false."
        )
        evidence_report_path.write_text(json.dumps(ev, indent=2) + "\n")

    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Reconcile blinded independent AI reviews for v3.")
    parser.add_argument("--dataset", type=Path, default=Path("data/sample/scenarios-v3.json"))
    parser.add_argument(
        "--episodes", type=Path, default=Path("outputs/evaluation-v3/episodes.json")
    )
    parser.add_argument("--verdicts-dir", type=Path, default=Path("outputs/evaluation-v3/verdicts"))
    parser.add_argument(
        "--output", type=Path, default=Path("docs/evidence/independent-ai-review-v3.json")
    )
    parser.add_argument(
        "--update-report", type=Path, default=Path("docs/evidence/evaluation-v3.json")
    )
    args = parser.parse_args()
    report = reconcile_ai_reviews(
        args.dataset, args.episodes, args.verdicts_dir, args.output, args.update_report
    )
    ag = report["agreement_with_executed_system"]
    print(
        f"Independently AI-reviewed: {report['total_reviewed']} workflows | "
        f"Agreement: {ag['numerator']}/{ag['denominator']} ({ag['rate']:.1%}) | "
        f"Disagreements: {report['disagreement_count']}"
    )


if __name__ == "__main__":
    main()
