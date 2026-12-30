"""Collect blinded intent labels and score a saved batch without rerunning the model."""

import argparse
import csv
import json
from pathlib import Path

from resolveflow.domain.common import canonical
from resolveflow.evaluation.batch import DATA, metrics
from resolveflow.evaluation.routing import LABELS


def export(cases, path):
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["id", "message", "label"])
        for message, _ in cases:
            writer.writerow([canonical(message), message, ""])


def rescore(cases, report, labels):
    if canonical(cases) != report["data_hash"]:
        raise ValueError("The batch and messages have different versions")
    reviewed = {}
    ids = {canonical(m) for m, _ in cases}
    for item in labels:
        uid = item["id"]
        if uid not in ids or canonical(item["message"]) != uid or uid in reviewed:
            raise ValueError("Unknown, edited or duplicate message")
        if item["label"] not in LABELS:
            raise ValueError("Every message needs exactly one permitted label")
        reviewed[uid] = item["label"]
    if set(reviewed) != ids or len(ids) != len(cases):
        raise ValueError("Review must cover the entire batch")
    rows = []
    disagreements = []
    for i, ((message, original), prediction) in enumerate(zip(cases, report["rows"], strict=True)):
        if prediction["index"] != i or prediction["expected"] != original:
            raise ValueError("Mismatched prediction row")
        chosen = reviewed[canonical(message)]
        if chosen != original:
            disagreements.append(i)
        rows.append({**prediction, "expected": chosen})
    return {
        "data_hash": report["data_hash"],
        "review_hash": canonical(reviewed),
        "changed_indices": disagreements,
        "rules": metrics(rows, "rules"),
        "gemini": metrics(rows, "gemini"),
    }


def main():
    parser = argparse.ArgumentParser(description="Labels: " + ", ".join(LABELS))
    parser.add_argument("sheet", type=Path)
    parser.add_argument("--score", type=Path)
    args = parser.parse_args()
    cases = json.loads(DATA.read_text())
    if args.score:
        with args.sheet.open(encoding="utf-8-sig", newline="") as stream:
            print(
                json.dumps(
                    rescore(cases, json.loads(args.score.read_text()), csv.DictReader(stream)),
                    indent=2,
                )
            )
    else:
        args.sheet.parent.mkdir(exist_ok=True, parents=True)
        export(cases, args.sheet)


if __name__ == "__main__":
    main()
