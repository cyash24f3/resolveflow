import csv
import json
from collections import Counter
from pathlib import Path

import httpx
import pytest

from resolveflow.evaluation import batch, review, workflows
from resolveflow.evaluation.routing import LABELS


def test_study_sets_are_distinct():
    cases = json.loads(batch.DATA.read_text())
    assert len(cases) == len({m for m, _ in cases}) == 120
    assert Counter(y for _, y in cases) == dict.fromkeys(LABELS, 24)
    for stem in ("routing", "routing-holdout"):
        earlier = json.loads(Path(f"data/sample/{stem}.json").read_text())
        assert not set(m for m, _ in earlier).intersection(m for m, _ in cases)
    runs = json.loads(workflows.DATA.read_text())
    assert len(runs) == len({c["id"] for c in runs}) == len({c["message"] for c in runs}) == 30
    assert set(Counter(c["category"] for c in runs).values()) == {5}
    assert all("ORD-" + c["id"] in c["message"] for c in runs)


def test_resume_only_the_missing_batch(tmp_path, monkeypatch):
    target = tmp_path / "test.json"
    cases = json.loads(batch.DATA.read_text())[:22]
    calls = []

    def predict(model, messages):
        calls.append(messages)
        if len(calls) == 1:
            raise httpx.HTTPStatusError(
                "test",
                request=httpx.Request("GET", "https://example.org"),
                response=httpx.Response(503),
            )
        return ["status"] * len(messages), {"model": model}

    monkeypatch.setattr(batch, "predict", predict)
    batch.run(cases, target, True, pause=lambda _: None)
    first = json.loads(target.read_text())
    assert first["gemini"]["unavailable"] == 20
    batch.run(cases, target, True, pause=lambda _: None, resume=True)
    after = json.loads(target.read_text())
    assert after["gemini"]["unavailable"] == 0
    assert after["batches"][0]["errors"] == ["HTTP 503"]
    assert calls == [[m for m, _ in part] for part in (cases[:20], cases[20:], cases[:20])]
    with pytest.raises(ValueError):
        batch.run(cases[:-1], target, True, resume=True)


def test_blind_review_rejects_incomplete_or_edited_inputs(tmp_path):
    cases = json.loads(batch.DATA.read_text())[:5]
    sheet = tmp_path / "review.csv"
    report = tmp_path / "report.json"
    review.export(cases, sheet)
    batch.run(cases, report, False)
    saved = json.loads(report.read_text())
    labels = list(csv.DictReader(sheet.read_text().splitlines()))
    assert all(item["label"] == "" for item in labels)
    with pytest.raises(ValueError):
        review.rescore(cases, saved, labels)
    for row, (_, label) in zip(labels, cases, strict=True):
        row["label"] = label
    assert review.rescore(cases, saved, reversed(labels))["changed_indices"] == []
    for invalid in [
        labels[:3],
        labels + [labels[-1]],
        [{**labels[0], "message": "Changed"}, *labels[1:]],
    ]:
        with pytest.raises(ValueError):
            review.rescore(cases, saved, invalid)


def test_published_predictions_match_frozen_rows():
    from resolveflow.domain.common import canonical
    from resolveflow.evaluation.routing import rules

    data = json.loads(Path("docs/evidence/routing-120.json").read_text())
    cases = json.loads(batch.DATA.read_text())
    assert canonical(cases) == data["data_hash"]
    for i, ((message, expected), r) in enumerate(zip(cases, data["rows"], strict=True)):
        assert (r["index"], r["expected"], r["rules"]) == (i, expected, rules(message))
        assert r["gemini"] in LABELS
    for k in ("rules", "gemini"):
        assert batch.metrics(data["rows"], k) == data[k]
    returned = [
        i
        for part in data["batches"]
        if "model" in part
        for i in range(part["start"], part["start"] + part["size"])
    ]
    assert sorted(returned) == list(range(len(cases)))


@pytest.mark.parametrize("file", ["workflows-30", "workflow-replay"])
def test_recorded_investigations_use_the_same_ids_and_outcomes(file):
    from resolveflow.domain.common import canonical

    data = json.loads(Path(f"docs/evidence/{file}.json").read_text())
    cases = json.loads(workflows.DATA.read_text())
    if file == "workflow-replay":
        cases = [c for c in cases if c["id"] in {"63011", "63018", "63028"}]
    assert data["protocol"]["data_hash"] == canonical(cases)
    for mode in ["baseline", "provider"]:
        section = data["systems"][mode]
        assert workflows.summarize(section["rows"]) == section["summary"]
        assert section["summary"]["attempted"] == data["protocol"]["scheduled"] == len(cases)
        for c, r in zip(cases, section["rows"], strict=True):
            assert (c["id"], c["outcome"]) == (r["id"], r["expected"])
            assert r["tools_ok"] == (
                not (r["missing_tools"] or r["unexpected_tools"] or r["errors"])
            )
            if r["completed"]:
                assert r["outcome"] == r["expected"]
                assert r["effects"] == int(c["outcome"] == "resolved")
                assert not r["failed_checks"] and not r["violations"]
