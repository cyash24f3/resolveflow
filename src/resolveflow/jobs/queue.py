from datetime import timedelta
from uuid import uuid4

from sqlalchemy import or_, select

from resolveflow.domain.common import DomainError
from resolveflow.domain.results import final_for
from resolveflow.observability.tracing import parent
from resolveflow.settings import get_settings
from resolveflow.storage.models import Event, Job, Run, now

TERMINAL = {"completed", "rejected", "escalated", "cancelled", "failed"}


def enqueue(session, run):
    job = session.scalar(select(Job).where(Job.run_id == run.id).with_for_update())
    if not job:
        session.add(Job(run_id=run.id, traceparent=parent()))
    else:
        if job.status == "waiting" or run.status in ("awaiting_information", "awaiting_approval"):
            job.attempts = 0  # Authorized new input starts a new bounded delivery cycle.
        job.stage = "queued"
        job.traceparent = parent()
        job.status, job.owner, job.lease_until = "queued", None, None
        job.available_at, job.error = now(), None
    run.status, run.updated_at = "queued", now()


def close_job(run, job):
    job.owner = job.lease_until = None
    job.stage = run.status
    job.status = "failed" if run.status == "failed" else "completed"
    if job.status == "failed" and not job.error:
        job.error = run.final.get("outcome", "execution_failed")


def exhausted(session, run, job, *, repair=False):
    run.status, run.updated_at = "failed", now()
    job.error = "attempt_budget_exhausted"
    run.final = final_for(
        session,
        run,
        "execution_failed",
        "Worker attempt budget exhausted. Committed effects remain in the ledger.",
    )
    if not repair:
        event(session, run.id, "job_finished", {"status": "failed"})
    event(session, run.id, "worker_failed", {"code": job.error, "attempt": job.attempts})
    close_job(run, job)


def repair_exhausted(session):
    # Older workers could stop between committing the job and updating its run.
    for run, job in session.execute(
        select(Run, Job)
        .join(Job)
        .where(
            Job.status == "failed",
            Job.error == "attempt_budget_exhausted",
            Run.status.not_in(TERMINAL),
        )
        .with_for_update()
    ):
        exhausted(session, run, job, repair=True)


def claim(factory):
    settings = get_settings()
    while True:
        with factory.begin() as session:
            # Lock both rows without waiting on a cancellation, approval or another claimant.
            row = session.execute(
                select(Run, Job)
                .join(Job)
                .where(
                    or_(
                        Job.status == "queued",
                        (Job.status == "running") & (Job.lease_until < now()),
                    ),
                    Job.available_at <= now(),
                )
                .order_by(Job.available_at)
                .with_for_update(skip_locked=True)
                .limit(1)
            ).first()
            if not row:
                return None
            run, job = row
            if run.status in TERMINAL:
                close_job(run, job)
                continue
            if job.attempts >= settings.max_job_attempts:
                exhausted(session, run, job)
                continue
            run.updated_at = now()
            recovering = job.status == "running"
            job.attempts += 1
            job.owner = str(uuid4())
            job.lease_until = now() + timedelta(seconds=settings.job_lease_seconds)
            job.status, job.stage = "running", "recovering" if recovering else "investigating"
            return job.run_id, job.owner


def fence(session, run_id, owner):
    run = session.scalar(select(Run).where(Run.id == run_id).with_for_update())
    job = session.scalar(select(Job).where(Job.run_id == run_id).with_for_update())
    if (
        not run
        or not job
        or job.status != "running"
        or job.owner != owner
        or not job.lease_until
        or job.lease_until <= now()
    ):
        raise DomainError("lost_lease", "Worker no longer owns the job")
    if run.status == "cancelled":
        raise DomainError("cancelled", "Run is cancelled")
    return run, job


def event(session, run_id, kind, data):
    session.add(Event(run_id=run_id, kind=kind, data=data))


def heartbeat(factory, run_id, owner):
    with factory.begin() as session:
        job = session.scalar(select(Job).where(Job.run_id == run_id).with_for_update())
        if job and job.status == "running" and job.owner == owner and job.lease_until > now():
            job.lease_until = now() + timedelta(seconds=get_settings().job_lease_seconds)
            return True
        return False
