"""Process liveness is independent of the per-delivery lease renewal thread."""

from datetime import timedelta

from sqlalchemy import case, delete, func, select
from sqlalchemy.dialects.postgresql import insert

from resolveflow.settings import get_settings
from resolveflow.storage.models import Effect, Event, Job, RefundCheck, Run, WorkerHeartbeat, now

PULSE_SECONDS = 5


def pulse(factory, worker_id, busy):
    with factory.begin() as s:
        values = dict(seen_at=func.now(), capacity=get_settings().worker_concurrency, busy=busy)
        s.execute(
            insert(WorkerHeartbeat)
            .values(id=worker_id, **values)
            .on_conflict_do_update(index_elements=["id"], set_=values)
        )
        s.execute(
            delete(WorkerHeartbeat).where(WorkerHeartbeat.seen_at < func.now() - timedelta(days=1))
        )


def health_snapshot(s, ids=None):
    current = s.scalar(select(func.now()))
    cfg = get_settings()
    workers, busy, slots = s.execute(
        select(
            func.count(), func.sum(WorkerHeartbeat.busy), func.sum(WorkerHeartbeat.capacity)
        ).where(WorkerHeartbeat.seen_at >= current - timedelta(seconds=cfg.worker_timeout_seconds))
    ).one()
    eligible = case(
        (Job.status == "queued", Job.available_at),
        (Job.status == "running", func.greatest(Job.lease_until, Job.available_at)),
    )
    query = select(func.count(), func.min(eligible)).where(
        Job.status.in_(("queued", "running")), eligible <= current
    )
    if ids is not None:
        query = query.where(Job.run_id.in_(ids))
    # A wedged delivery can keep renewing a lease while the claim loop still pulses.
    stalled = (
        select(func.count())
        .select_from(Job)
        .join(Run)
        .where(
            Job.status == "running",
            Job.lease_until > current,
            Run.updated_at
            < current - timedelta(seconds=cfg.max_active_seconds + cfg.job_lease_seconds),
        )
    )
    if ids is not None:
        stalled = stalled.where(Job.run_id.in_(ids))
    stuck = s.scalar(stalled)
    depth, oldest = s.execute(query).one()
    age = (current - oldest).total_seconds() if oldest else 0
    return {
        "active_workers": workers,
        "busy_slots": busy or 0,
        "slots": slots or 0,
        "queue_depth": depth,
        "oldest_seconds": round(age, 2),
        "stalled_jobs": stuck,
        "degraded": not workers or bool(stuck) or age >= cfg.queue_age_limit_seconds,
    }


def can_retry(run, job):
    return (
        run.status == "failed"
        and job.status == "failed"
        and not run.state.get("retention_redacted")
        and job.attempts < get_settings().max_job_attempts
        and job.error in ("OperationalError", "provider_unavailable", "transient_failure")
    )


def operational_metrics(s, ids):
    # One-hour rolling window. Human waits are excluded from delivery latencies.
    cutoff = now() - timedelta(hours=1)
    starts, retries, recoveries, wait = s.execute(
        select(
            func.count(),
            func.count().filter(Event.data["attempt"].as_integer() > 1),
            func.count().filter(Event.data["stage"].as_string() == "recovering"),
            func.percentile_cont(0.95).within_group(Event.data["queue_wait_seconds"].as_float()),
        ).where(Event.run_id.in_(ids), Event.kind == "job_started", Event.created_at >= cutoff)
    ).one()
    finished, failures, duration = s.execute(
        select(
            func.count(),
            func.count().filter(Event.data["status"].as_string() == "failed"),
            func.percentile_cont(0.95).within_group(Event.data["processing_seconds"].as_float()),
        ).where(Event.run_id.in_(ids), Event.kind == "job_finished", Event.created_at >= cutoff)
    ).one()
    checks = s.execute(
        select(RefundCheck, Effect.order_id)
        .join(Effect)
        .where(Effect.run_id.in_(ids))
        .order_by(RefundCheck.checked_at.desc())
        .limit(10)
    )
    failed = s.execute(
        select(Run, Job)
        .join(Job)
        .where(Run.id.in_(ids), Job.status == "failed")
        .order_by(Run.updated_at.desc())
        .limit(25)
    )
    return {
        **health_snapshot(s, ids),
        "recoveries": recoveries,
        "duplicates": s.scalar(
            select(func.count())
            .select_from(Event)
            .where(
                Event.run_id.in_(ids),
                Event.kind == "duplicate_suppressed",
                Event.created_at >= cutoff,
            )
        ),
        "refund_checks": [
            {
                "order_id": order,
                "refund_id": check.refund_id,
                "result": check.result,
                "checked_at": check.checked_at.isoformat(),
            }
            for check, order in checks
        ],
        "starts": starts,
        "retries": retries,
        "finished": finished,
        "failed": failures,
        "queue_p95_seconds": wait,
        "processing_p95_seconds": duration,
        "failures": [
            {
                "id": run.id,
                "error": job.error,
                "attempts": job.attempts,
                "updated_at": run.updated_at.isoformat(),
                "can_retry": can_retry(run, job),
            }
            for run, job in failed
        ],
    }
