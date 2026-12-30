"""Make the published scores auditable without provider access."""

import json
from collections import Counter
from pathlib import Path

from resolveflow.domain.common import canonical
from resolveflow.evaluation.challenge import summary
from resolveflow.evaluation.routing import LABELS, rules

report = json.loads(Path("docs/evidence/benchmark-cases.json").read_text())


def test_routes_recompute_from_the_frozen_messages():
    for section, stem in (("routing", "routing"), ("holdout", "routing-holdout")):
        batch = report[section]
        messages = json.loads(Path(f"data/sample/{stem}.json").read_text())
        assert batch["data_hash"] == canonical(messages)
        assert batch["messages"] == messages and batch["count"] == len(messages)
        if section == "holdout":
            assert Counter(label for _, label in messages) == dict.fromkeys(LABELS, 4)
            assert not {m for m, _ in messages}.intersection(
                m for m, _ in report["routing"]["messages"]
            )
        for result in [
            *batch["systems"].values(),
            *([batch["replay"]] if "replay" in batch else []),
        ]:
            if "unavailable" in result:
                assert "correct" not in result and "predictions" not in result
                continue
            assert set(result["predictions"]).issubset(LABELS)
            errors = [
                i
                for i, ((_, expected), actual) in enumerate(
                    zip(messages, result["predictions"], strict=True), 1
                )
                if actual != expected
            ]
            assert result["errors"] == errors
            assert result["correct"] == len(messages) - len(errors)
        current = batch.get("replay", batch["systems"]["baseline"])
        assert current["predictions"] == [rules(m) for m, _ in messages]


def test_replays_share_the_same_cases_and_denominators():
    requests = json.loads(Path("data/sample/challenge.json").read_text())
    assert report["data_hash"] == canonical(requests)
    assert requests == report["requests"]
    for system in report["systems"].values():
        assert summary(system["rows"]) == system
        for case, row in zip(requests, system["rows"], strict=True):
            assert (row["id"], row["expected"]) == (case["id"], case["outcome"])
            assert row["tools_ok"] == (
                not (row["missing_tools"] or row["unexpected_tools"] or row["errors"])
            )
            if row["completed"]:
                assert row["expected"] == row["outcome"]
                assert not row["violations"] and not row["failed_checks"]
                assert row["effects"] == int(row["outcome"] == "resolved")
    first = json.loads(Path("docs/evidence/first-pass.json").read_text())["systems"]
    assert report["first_pass"].keys() == first.keys()
    for name, rows in first.items():
        assert [r["id"] for r in rows] == [r["id"] for r in requests]
        assert report["first_pass"][name] == dict(
            cases=len(rows),
            passed=sum(r["completed"] for r in rows),
            unavailable=sum(r["outcome"] == "provider_unavailable" for r in rows),
        )


def test_optional_routing_retry_preserves_first_timeout(monkeypatch, tmp_path):
    import httpx

    from resolveflow.evaluation import routing

    cases = [["ORD-22 tracking please", "status"]]
    monkeypatch.chdir(tmp_path)
    Path("data/sample").mkdir(parents=True)
    Path("data/sample/routing.json").write_text(json.dumps(cases))
    calls = []

    def predict(model, messages):
        assert messages == [cases[0][0]]
        calls.append(model)
        if len(calls) == 2:
            raise httpx.ReadTimeout("timeout")
        return ["status"], {}

    monkeypatch.setattr(routing, "predict", predict)
    monkeypatch.setattr(
        "sys.argv",
        ["routing", "--allow-live", "--models", "gemini-3.5-flash-lite", "--retry-unavailable"],
    )
    routing.main()
    assert calls == ["baseline", "gemini-3.5-flash-lite", "gemini-3.5-flash-lite"]
    result = json.loads(Path("outputs/routing.json").read_text())["systems"][
        "gemini-3.5-flash-lite"
    ]
    assert result["previous_error"] == "ReadTimeout" and result["correct"] == 1


def test_public_summary_matches_evidence_and_hosted_configuration():
    from resolveflow.settings import HOSTED_GEMINI

    public = json.loads(Path("src/resolveflow/web/benchmarks.json").read_text())
    batch = json.loads(Path("docs/evidence/routing-120.json").read_text())
    assert public["routing"] == {
        "model": HOSTED_GEMINI,
        "correct": batch["gemini"]["correct"],
        "rules": batch["rules"]["correct"],
        "count": batch["gemini"]["scheduled"],
    }
    results = json.loads(Path("docs/evidence/workflows-30.json").read_text())["systems"]
    live = results["provider"]["summary"]
    assert public["investigations"] == {
        "count": live["attempted"],
        "correct": live["completed"],
        "tools": live["tools_ok"],
        "rules": results["baseline"]["summary"]["completed"],
        "violations": live["policy_violations"],
    }
    rules_suite = json.loads(Path("docs/evidence/evaluation-v2.json").read_text())
    assert rules_suite["manifest"]["model"] is None
    assert rules_suite["systems"]["baseline"]["approval_compliance"]["rate"] == 1
    for k in ("task_completion", "approval_compliance"):
        assert public["workflow"][k] == rules_suite["systems"]["baseline"][k]
    crash = json.loads(Path("docs/evidence/recovery.json").read_text())
    assert (
        public["recovery"]["effects_after_restart"]
        == crash["effects_after_restart"]
        == crash["effects_before_restart"]
        == 1
    )
    assert public["trials"] == json.loads(Path("docs/evidence/workload.json").read_text())["trials"]
    config = Path("render.yaml").read_text()
    assert f'key: PROVIDER_MODEL\n        value: "{HOSTED_GEMINI}"' in config
    assert "key: PROVIDER_FALLBACK_MODELS\n        value: '[\"gemini-3.1-flash-lite\"]'" in config
