import argparse
import json
import signal
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any
from uuid import uuid4

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command
from opentelemetry.trace import SpanKind
from sqlalchemy import select

from resolveflow.agent.providers import Provider
from resolveflow.agent.workflow import Workflow
from resolveflow.domain.common import DomainError, clock
from resolveflow.domain.results import final_for
from resolveflow.jobs.notifications import deliver_one
from resolveflow.jobs.queue import TERMINAL, claim, close_job, event, fence, heartbeat
from resolveflow.observability.operations import PULSE_SECONDS, pulse
from resolveflow.observability.tracing import propagation, span
from resolveflow.settings import get_settings
from resolveflow.storage.db import sessions
from resolveflow.storage.models import Job, Proposal, Run, now

stop = threading.Event()


def process(factory, saver, run_id, owner, provider=None):
    started = time.monotonic()
    finished = threading.Event()

    def renew():
        while not finished.wait(max(1, get_settings().job_lease_seconds / 3)):
            if not heartbeat(factory, run_id, owner):
                break

    thread = threading.Thread(target=renew, daemon=True)
    thread.start()
    try:
        with factory.begin() as s:
            run, job = fence(s, run_id, owner)
            if run.status in TERMINAL:
                close_job(run, job)
                return
            event(
                s,
                run_id,
                "job_started",
                {
                    "job_id": job.id,
                    "attempt": job.attempts,
                    "stage": job.stage,
                    "queue_wait_seconds": max(0, (now() - job.available_at).total_seconds()),
                    "mode": run.mode,
                },
            )
            context = propagation.extract(
                {"traceparent": job.traceparent} if job.traceparent else {}
            )
            attrs = {
                "queue.wait_ms": max(0, (now() - job.available_at).total_seconds() * 1000),
                "job.attempt": job.attempts,
                "run.mode": run.mode,
            }
        with span(
            "job.process", context=context, kind=SpanKind.CONSUMER, attributes=attrs
        ) as delivery:
            if run.mode == "provider" and provider is None:
                with Provider.connection() as client:
                    investigate(factory, saver, run_id, owner, Provider(client), delivery, started)
            else:
                investigate(factory, saver, run_id, owner, provider, delivery, started)
    except DomainError as exc:
        if exc.code not in ("lost_lease", "cancelled"):
            fail(factory, run_id, owner, exc.code, started)
    except Exception as exc:
        # Do not log private exception payloads, SQL parameters or customer text.
        print(
            json.dumps({"run_id": run_id, "event": "worker_error", "type": type(exc).__name__}),
            flush=True,
        )
        fail(factory, run_id, owner, type(exc).__name__, started)
        if __import__("os").getenv("RESOLVEFLOW_DEBUG") == "1":
            raise
    finally:
        finished.set()
        thread.join(timeout=1)


def investigate(factory, saver, run_id, owner, provider, delivery, started):
    flow = Workflow(factory, saver, run_id, owner, provider)
    config: RunnableConfig = {"configurable": {"thread_id": run_id}, "recursion_limit": 100}
    snapshot = flow.graph.get_state(config)
    # An interrupt is resumed only after authorized input/decision was persisted by API.
    has_interrupt = any(t.interrupts for t in snapshot.tasks)
    value: Any = (
        Command(resume="application_authorized_resume")
        if has_interrupt
        else None
        if snapshot.next
        else {"run_id": run_id}
    )
    flow.graph.invoke(value, config, durability="sync")
    with factory.begin() as s:
        run, job = fence(s, run_id, owner)
        job.status = (
            "waiting"
            if run.status in ("awaiting_information", "awaiting_approval")
            else "completed"
        )
        if run.status == "failed":
            job.status, job.error = "failed", run.final.get("outcome", "execution_failed")
        job.stage, job.owner, job.lease_until = run.status, None, None
        finished_event(s, job, started)
        delivery.set_attribute("job.status", job.status)
        delivery.set_attribute("run.status", run.status)


def finished_event(s, job, started):
    event(
        s,
        job.run_id,
        "job_finished",
        {
            "status": job.status,
            "processing_seconds": time.monotonic() - started if started is not None else None,
        },
    )


def fail(factory, run_id, owner, code, started=None):
    try:
        with factory.begin() as s:
            run, job = fence(s, run_id, owner)
            if run.status in TERMINAL:
                close_job(run, job)
                return
            run.updated_at = now()
            job.stage, job.owner, job.lease_until = "failed", None, None
            run.status, job.status, job.error = "failed", "failed", code
            run.final = final_for(
                s,
                run,
                "execution_failed",
                f"Technical execution failed ({code}); consult protected trace. Committed effects remain visible.",
            )
            finished_event(s, job, started)
            event(s, run_id, "worker_failed", {"code": code})
    except DomainError:
        pass


def expire_pending(factory):
    with factory() as s:
        ids = list(
            s.scalars(
                select(Run.id)
                .join(Proposal, Run.proposal_id == Proposal.id)
                .where(Run.status == "awaiting_approval", Proposal.status == "pending")
                .order_by(Proposal.expires_at)
                .limit(100)
            )
        )
    for id_ in ids:
        with factory.begin() as s:
            run = s.scalar(select(Run).where(Run.id == id_).with_for_update(skip_locked=True))
            if not run or run.status != "awaiting_approval":
                continue
            job = s.scalar(select(Job).where(Job.run_id == id_).with_for_update())
            proposal = s.get(Proposal, run.proposal_id)
            if (
                job
                and proposal
                and job.status == "waiting"
                and proposal.status == "pending"
                and proposal.expires_at <= clock(run)
            ):
                proposal.status = "expired"
                run.status, job.status = "escalated", "completed"
                run.updated_at = now()
                run.final = final_for(
                    s,
                    run,
                    "escalated",
                    "Approval expired. Start a fresh investigation to obtain an updated proposal.",
                )
                event(s, id_, "approval_expired", {"proposal_id": proposal.id})


def deliver(factory, found):
    # Each concurrent delivery owns its checkpoint connection and workflow.
    with PostgresSaver.from_conn_string(get_settings().checkpoint_url) as saver:
        process(factory, saver, *found)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    factory = sessions()
    if args.once:
        if found := claim(factory):
            deliver(factory, found)
        return
    worker_id = str(uuid4())
    next_pulse = 0.0
    last_sweep = 0.0
    next_receipt = 0.0
    receipt_future: Future | None = None
    with (
        ThreadPoolExecutor(max_workers=get_settings().worker_concurrency) as pool,
        ThreadPoolExecutor(max_workers=1) as sender,
    ):
        pending: set[Future] = set()
        while not stop.is_set():
            completed = {future for future in pending if future.done()}
            for future in completed:
                try:
                    future.result()
                except Exception as exc:
                    # A failed connection leaves an expiring lease. A fresh worker may reclaim it.
                    print(
                        json.dumps({"event": "delivery_error", "type": type(exc).__name__}),
                        flush=True,
                    )
            pending -= completed
            if time.monotonic() >= next_pulse:
                pulse(factory, worker_id, len(pending))
                next_pulse = time.monotonic() + PULSE_SECONDS
            if time.monotonic() - last_sweep >= 30:
                expire_pending(factory)
                last_sweep = time.monotonic()
            if (
                get_settings().receipt_url
                and time.monotonic() >= next_receipt
                and (receipt_future is None or receipt_future.done())
            ):
                if receipt_future and receipt_future.exception():
                    print(
                        json.dumps(
                            {
                                "event": "receipt_error",
                                "type": type(receipt_future.exception()).__name__,
                            }
                        ),
                        flush=True,
                    )
                receipt_future = sender.submit(deliver_one, factory)
                next_receipt = time.monotonic() + 1
            found = claim(factory) if len(pending) < get_settings().worker_concurrency else None
            if found:
                pending.add(pool.submit(deliver, factory, found))
            else:
                stop.wait(min(get_settings().worker_idle_seconds, PULSE_SECONDS))


if __name__ == "__main__":
    main()
