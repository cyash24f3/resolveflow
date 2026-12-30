"""Workspace invalidations and scoped live step-progress SSE signals."""

import asyncio
import json

from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from resolveflow.api.auth import identity
from resolveflow.domain.common import DomainError
from resolveflow.storage.models import Run


def snapshot(factory, scope):
    with factory() as s:
        return s.execute(
            select(Run.id, Run.status, Run.updated_at)
            .where(Run.workspace == scope.workspace, Run.customer_id.in_(scope.customers))
            .order_by(Run.updated_at.desc(), Run.id)
            .limit(30)
        ).all()


def progress_snapshot(factory, scope):
    """Return lightweight scoped step progress without customer text or PII."""
    with factory() as s:
        rows = s.scalars(
            select(Run)
            .where(Run.workspace == scope.workspace, Run.customer_id.in_(scope.customers))
            .order_by(Run.updated_at.desc(), Run.id)
            .limit(30)
        ).all()
        items = []
        for run in rows:
            state = run.state or {}
            observations = state.get("observations") or []
            tools = [obs.get("tool") for obs in observations if isinstance(obs, dict)]
            items.append(
                {
                    "run_id": run.id,
                    "status": run.status,
                    "updated_at": run.updated_at.isoformat(),
                    "step_count": len(tools),
                    "latest_tool": tools[-1] if tools else None,
                    "tools": tools,
                    "model_calls": int(state.get("model_calls", 0)),
                    "llm_seconds": round(float(state.get("llm_seconds", 0.0)), 4),
                    "pacing_seconds": round(float(state.get("pacing_seconds", 0.0)), 4),
                    "tool_db_seconds": round(float(state.get("tool_db_seconds", 0.0)), 4),
                    "active_seconds": round(float(state.get("active_seconds", 0.0)), 4),
                }
            )
        return items


async def updates(request, factory, scope):
    previous = None
    # Reconnect periodically to recheck credentials and recover from silent proxies.
    for tick in range(240):
        if await request.is_disconnected():
            return
        if tick and tick % 20 == 0:
            try:
                if await run_in_threadpool(identity, request) != scope:
                    return
            except DomainError:
                return
        current = await run_in_threadpool(progress_snapshot, factory, scope)
        # The initial signal covers changes missed while disconnected; progress
        # carries scoped live step metadata alongside the standard refresh trigger.
        if current != previous:
            payload = json.dumps({"runs": current[:10]})
            yield f"retry: 3000\nevent: progress\ndata: {payload}\n\n"
            yield "data: refresh\n\n"
            previous = current
        elif tick % 20 == 0:
            yield ": keepalive\n\n"
        await asyncio.sleep(0.5)
