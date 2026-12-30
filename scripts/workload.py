"""Exercise the real claim/checkpoint path in a disposable local PostgreSQL schema."""

import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

from langgraph.checkpoint.postgres import PostgresSaver
from sqlalchemy import select, text
from sqlalchemy.engine import make_url

from resolveflow.evaluation.challenge import family
from resolveflow.evaluation.runner import IsolatedDB, percentile, setup
from resolveflow.jobs.queue import claim
from resolveflow.jobs.worker import process
from resolveflow.settings import get_settings
from resolveflow.storage.models import Effect, Event, Job, Run


def stats(times):
    return {
        k: round(percentile(times, p) * 1000, 1) for k, p in [("p50_ms", 0.5), ("p95_ms", 0.95)]
    }


def trial(db, workers, count):
    db.reset()
    expected = {}
    with db.factory.begin() as s:
        for i in range(count):
            key = f"P{i:04}"
            category, msg, status = [
                ("missing_order", "The shade is broken. Replace it.", "awaiting_information"),
                ("status", f"Where is ORD-{key}?", "completed"),
                ("cancellation", f"Cancel ORD-{key} please", "awaiting_approval"),
            ][i % 3]
            case = family(dict(id=key, category=category, message=msg, outcome="unused"))
            expected[setup(s, case, "baseline")] = status
    barrier = Barrier(workers + 1, timeout=30)

    def work():
        with PostgresSaver.from_conn_string(db.checkpoint_url) as saver:
            barrier.wait()
            while job := claim(db.factory):
                process(db.factory, saver, *job)

    with ThreadPoolExecutor(workers) as pool:
        tasks = [pool.submit(work) for _ in range(workers)]
        with db.factory.begin() as s:
            s.execute(text("UPDATE jobs SET available_at=clock_timestamp()"))
        start = time.perf_counter()
        barrier.wait()
        for task in tasks:
            task.result()
    wall = time.perf_counter() - start
    with db.factory() as s:
        runs = list(s.scalars(select(Run)))
        jobs = {j.run_id: j for j in s.scalars(select(Job))}
        waits = [
            e.data["queue_wait_seconds"]
            for e in s.scalars(select(Event).where(Event.kind == "job_started"))
        ]
        elapsed = [(r.updated_at - jobs[r.id].available_at).total_seconds() for r in runs]
        failures = sum(r.status != expected[r.id] for r in runs)
        assert len(runs) == len(waits) == count and not s.scalar(select(Effect))
        assert not failures and min(elapsed) >= 0
    return dict(
        workers=workers,
        jobs=count,
        errors=failures,
        seconds=round(wall, 3),
        jobs_per_second=round(count / wall, 2),
        queue_wait=stats(waits),
        until_decision=stats(elapsed),
    )


def profile(db):
    # EXPLAIN executes a locking read. Restrict it to this script's own schema.
    with db.engine.begin() as c:
        c.execute(text("ANALYZE jobs"))
        result = c.execute(
            text("""EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON)
        SELECT * FROM runs JOIN jobs ON jobs.run_id=runs.id
        WHERE (jobs.status='queued' OR (jobs.status='running' AND lease_until<now()))
        AND available_at<=now() ORDER BY available_at LIMIT 1 FOR UPDATE SKIP LOCKED""")
        ).scalar_one()[0]
        return result


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--jobs", type=int, choices=range(3, 301), default=48, metavar="3..300")
    args = p.parse_args()
    if make_url(get_settings().database_url).host not in ("localhost", "127.0.0.1", "::1"):
        p.error("Use a local PostgreSQL database")
    with IsolatedDB() as db:
        rows = []
        for workers in (1, 2, 4):
            rows.append(trial(db, workers, args.jobs))
            print(rows[-1], flush=True)
        with db.factory.begin() as s:
            s.execute(text("UPDATE jobs SET status='queued' WHERE id=(SELECT min(id) FROM jobs)"))
        report = {
            "scope": "Local PostgreSQL, warm connections, burst of baseline jobs. Equal parts clarification, tracking and pre-approval. Excludes human waits and external calls.",
            "trials": rows,
            "claim_plan": profile(db),
        }
        Path("outputs").mkdir(exist_ok=True)
        Path("outputs/workload.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
