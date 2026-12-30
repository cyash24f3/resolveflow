"""Drive real workers and control actions against a disposable local schema."""

import argparse
import json
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from langgraph.checkpoint.postgres import PostgresSaver
from sqlalchemy import select
from sqlalchemy.engine import make_url

from resolveflow.api import app
from resolveflow.approvals.service import decide
from resolveflow.domain.common import Scope
from resolveflow.evaluation.challenge import family
from resolveflow.evaluation.runner import IsolatedDB, setup
from resolveflow.jobs.queue import claim
from resolveflow.jobs.worker import fail, process
from resolveflow.settings import get_settings
from resolveflow.storage.models import Approval, Effect, Job, Proposal, Run, now

EXPECTED = {
    "track": "completed",
    "approve": "completed",
    "reject": "rejected",
    "cancel": "cancelled",
    "retry": "completed",
    "abandon": "completed",
}


def trial(db, count, workers=4):
    db.reset()
    scenarios = {}
    with db.factory.begin() as s:
        for i in range(count):
            key = f"M{i:05}"
            kind = list(EXPECTED)[i % len(EXPECTED)]
            review = kind in ("approve", "reject")
            case = family(
                dict(
                    id=key,
                    category="cancellation" if review else "status",
                    message=f"Please cancel ORD-{key}." if review else f"Where is ORD-{key}?",
                    outcome="unused",
                )
            )
            scenarios[setup(s, case, "baseline")] = kind
    barrier = Barrier(workers, timeout=30)

    def work():
        with PostgresSaver.from_conn_string(db.checkpoint_url) as saver:
            barrier.wait()
            while found := claim(db.factory):
                run_id, owner = found
                kind = scenarios[run_id]
                with db.factory() as s:
                    attempt = s.scalar(select(Job.attempts).where(Job.run_id == run_id))
                if kind == "cancel":
                    app.cancel(run_id, Scope("operator", "operator", "demo", ("C-100",)))
                    # A stale delivery after cancellation must lose its fence.
                elif kind == "retry" and attempt == 1:
                    fail(db.factory, run_id, owner, "transient_failure")
                    app.retry(run_id, Scope("developer", "developer", "demo", ("C-100",)))
                    continue
                elif kind == "abandon" and attempt == 1:
                    with db.factory.begin() as s:
                        job = s.scalar(select(Job).where(Job.run_id == run_id).with_for_update())
                        job.lease_until = now() - timedelta(seconds=1)
                    continue
                process(db.factory, saver, *found)
                if kind in ("approve", "reject"):
                    with db.factory.begin() as s:
                        run = s.get(Run, run_id)
                        if run.status == "awaiting_approval":
                            p = s.get(Proposal, run.proposal_id)
                            decide(
                                s,
                                Scope("reviewer", "supervisor", "demo", ("C-100",)),
                                p.id,
                                kind,
                                p.revision,
                                p.payload_hash,
                            )

    start = time.perf_counter()
    with (
        patch.object(app, "sessions", return_value=db.factory),
        ThreadPoolExecutor(workers) as pool,
    ):
        futures = [pool.submit(work) for _ in range(workers)]
        for future in futures:
            future.result()
    with db.factory() as s:
        rows = s.execute(select(Run, Job).join(Job)).all()
        effects = Counter(s.scalars(select(Effect.run_id)))
        assert len(rows) == count
        for run, job in rows:
            kind = scenarios[run.id]
            assert run.status == EXPECTED[kind], (kind, run.status, run.final)
            assert job.status == "completed" and job.owner is None and job.lease_until is None
            assert job.attempts == (2 if kind in ("retry", "abandon") else 1)
            assert effects[run.id] == int(kind == "approve")
        decisions = Counter(s.scalars(select(Approval.decision)))
        assert decisions == {k: list(scenarios.values()).count(k) for k in ("approve", "reject")}
    return dict(
        jobs=count,
        workers=workers,
        scenarios=Counter(scenarios.values()),
        outcomes=Counter(r.status for r, _ in rows),
        effects=sum(effects.values()),
        seconds=round(time.perf_counter() - start, 2),
        assertions_passed=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--jobs", type=int, choices=range(6, 601), default=240, metavar="6..600")
    args = parser.parse_args()
    settings = get_settings()
    if (
        make_url(settings.database_url).host not in ("localhost", "127.0.0.1", "::1")
        or settings.max_job_attempts < 2
    ):
        parser.error("Use local PostgreSQL and allow at least two job attempts")
    with IsolatedDB() as db:
        result = json.dumps(trial(db, args.jobs), indent=2)
        Path("outputs").mkdir(exist_ok=True)
        Path("outputs/mixed-workload.json").write_text(result + "\n")
        print(result)
