import hmac
import time
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from itsdangerous import BadSignature
from jinja2 import Environment, FileSystemLoader, select_autoescape
from opentelemetry.trace import SpanKind
from pydantic import Field, field_validator
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from resolveflow.api.auth import ROLES, identity, session_payload, signer
from resolveflow.api.security import consume_limit, verify_password
from resolveflow.api.updates import updates
from resolveflow.approvals.service import decide, scoped_run
from resolveflow.domain.common import DomainError, canonical, instant
from resolveflow.domain.policy import authorized_order
from resolveflow.domain.rates import reference_rates
from resolveflow.domain.refunds import reconcile
from resolveflow.domain.results import final_for
from resolveflow.jobs.queue import TERMINAL, enqueue, event
from resolveflow.observability.operations import can_retry, health_snapshot, operational_metrics
from resolveflow.observability.telemetry import run_timing_summary, telemetry_dashboard
from resolveflow.observability.tracing import span
from resolveflow.settings import get_settings
from resolveflow.storage.db import sessions
from resolveflow.storage.models import (
    Account,
    AuthSession,
    Case,
    Customer,
    Effect,
    Event,
    Job,
    Order,
    Policy,
    Proposal,
    Run,
    now,
    record,
)
from resolveflow.tools.contracts import Strict

WEB = Path(__file__).parents[1] / "web"
TEMPLATES = Environment(loader=FileSystemLoader(WEB), autoescape=select_autoescape(["html"]))
app = FastAPI(title="ResolveFlow · Simulated Support Operations", version="0.2.0")
app.mount("/static", StaticFiles(directory=WEB), name="static")


@app.middleware("http")
async def request_context(request: Request, call_next):
    request.state.request_id = str(uuid4())
    if (
        request.headers.get("content-length", "0").isdigit()
        and int(request.headers.get("content-length", "0")) > 16384
    ):
        return JSONResponse(
            {
                "error": {"code": "invalid_arguments", "message": "Request too large"},
                "request_id": request.state.request_id,
            },
            status_code=413,
        )
    # Enforce actual received bytes, including chunked requests without a length.
    if request.method not in ("GET", "HEAD"):
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 16384:
                return JSONResponse(
                    {"error": {"code": "invalid_arguments", "message": "Request too large"}},
                    status_code=413,
                )
        request._body = bytes(body)
    with span(
        "http.request", kind=SpanKind.SERVER, attributes={"http.request.method": request.method}
    ) as current:
        response = await call_next(request)
        route = getattr(request.scope.get("route"), "path", "other")
        current.update_name(request.method + " " + route)
        current.set_attribute("http.response.status_code", response.status_code)
        if current.is_recording():
            response.headers["X-Trace-ID"] = format(current.get_span_context().trace_id, "032x")
    response.headers["X-Request-ID"] = request.state.request_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'self'"
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(DomainError)
def domain_error(request, exc):
    return JSONResponse(
        {
            "error": {"code": exc.code, "message": exc.message},
            "request_id": request.state.request_id,
        },
        status_code=exc.status,
        headers={"Retry-After": "60"} if exc.status == 429 else None,
    )


@app.exception_handler(RequestValidationError)
def invalid_request(request, exc):
    return JSONResponse(
        {
            "error": {"code": "invalid_arguments", "message": "Request does not match the schema"},
            "request_id": request.state.request_id,
        },
        status_code=422,
    )


@app.get("/", response_class=HTMLResponse)
def index():
    cfg = get_settings()
    return TEMPLATES.get_template("index.html").render(
        demo_mode=cfg.demo_mode,
        public_demo_enabled=cfg.public_demo_enabled,
        environment_label="HOSTED SANDBOX" if cfg.remote_deployment else "LOCAL SANDBOX",
    )


@app.get("/api/v1/health")
def health():
    return {"status": "ok", "simulated": True, "version": "0.2.0"}


@app.get("/api/v1/config")
def public_config():
    cfg = get_settings()
    return {
        "public_demo": cfg.public_demo_enabled,
        "provider_enabled": cfg.provider_enabled,
        "model": cfg.provider_model if cfg.provider_enabled else None,
        "default_mode": "baseline",
        "version": "0.2.0",
    }


@app.post("/api/v1/webhooks/stripe")
async def stripe_webhook(request: Request):
    return await run_in_threadpool(
        reconcile, sessions(), await request.body(), request.headers.get("stripe-signature", "")
    )


@app.get("/api/v1/ready", responses={503: {"description": "Service degraded or unavailable"}})
def ready():
    try:
        with sessions()() as s:
            s.execute(text("SELECT 1 FROM checkpoints LIMIT 1"))
            seeded = s.get(Customer, "C-100") is not None
            data = health_snapshot(s)
        if not seeded:
            raise DomainError("unavailable", "Sandbox is not initialized", 503)
    except DomainError:
        raise
    except Exception as exc:
        raise DomainError("unavailable", "Database/checkpointer is unavailable", 503) from exc
    return JSONResponse(
        {
            **data,
            "status": "degraded" if data["degraded"] else "ready",
            "database": "available",
            "checkpointer": "available",
            "provider": "configured_unverified" if get_settings().provider_enabled else "disabled",
            "demo_mode": get_settings().demo_mode,
        },
        status_code=503 if data["degraded"] else 200,
    )


class Login(Strict):
    role: str = Field(pattern="^(operator|supervisor|developer)$")
    username: str | None = Field(None, min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(min_length=1, max_length=200)


def set_session(role, actor=None, workspace="demo", customers=None, old_session=None):
    customers = list(customers if customers is not None else ROLES[role])
    with sessions().begin() as s:
        if old_session and (previous := s.get(AuthSession, old_session)):
            previous.revoked = True
        active = AuthSession(
            actor=actor or role,
            role=role,
            workspace=workspace,
            customers=customers,
            expires_at=now() + timedelta(hours=8),
        )
        s.add(active)
        s.flush()
        data = session_payload(role, active.actor, active.id)
    response = JSONResponse(
        {
            "role": role,
            "csrf": data["csrf"],
            "customers": customers,
            "actor": active.actor,
            "workspace": workspace,
            "guest": workspace.startswith("guest-"),
            "demo": get_settings().demo_mode,
            "provider_enabled": get_settings().provider_enabled,
        }
    )
    response.set_cookie(
        "rf_session",
        signer().dumps(data),
        httponly=True,
        secure=get_settings().cookie_secure,
        samesite="strict",
        max_age=28800,
    )
    return response


@app.post("/api/v1/auth/login")
def login(body: Login):
    cfg = get_settings()
    if cfg.public_read_only:
        raise DomainError("forbidden", "Public mode is read only", 403)
    username = body.username or body.role
    consume_limit(sessions(), "login", username, 10)
    with sessions()() as s:
        account = s.get(Account, username)
    expected = getattr(cfg, f"{body.role}_password").get_secret_value()
    valid = bool(
        account
        and account.active
        and account.role == body.role
        and verify_password(body.password, account.password_hash)
    )
    # Compatibility for local/tests before CLI provisioning; remote logins use
    # persisted password hashes and individual accounts exclusively.
    if not account and not cfg.remote_deployment and not body.username:
        valid = bool(expected and hmac.compare_digest(expected, body.password))
    if not valid:
        time.sleep(0.1)
        raise DomainError("unauthorized", "Invalid credentials", 401)
    return set_session(
        body.role,
        username,
        account.workspace if account else "demo",
        account.customers if account else None,
    )


@app.post("/api/v1/auth/demo/{role}")
def demo_login(role: str, request: Request):
    if (
        not get_settings().demo_mode
        or get_settings().public_read_only
        or role not in ROLES
        or (request.client and request.client.host not in ("127.0.0.1", "::1", "testclient"))
    ):
        raise DomainError("forbidden", "Isolated local demo is unavailable", 403)
    return set_session(role)


class GuestLogin(Strict):
    role: str = Field("operator", pattern="^(operator|supervisor)$")


@app.post("/api/v1/auth/guest")
def guest_login(body: GuestLogin, request: Request):
    cfg = get_settings()
    if not cfg.public_demo_enabled or cfg.public_read_only:
        raise DomainError("forbidden", "Interactive public demo is unavailable", 403)
    origin = request.headers.get("origin")
    if origin and origin.rstrip("/") != str(request.base_url).rstrip("/").replace(
        "http://", "https://" if cfg.cookie_secure else "http://"
    ):
        raise DomainError("forbidden", "Cross-origin sign-in is unavailable", 403)
    payload = None
    try:
        payload = signer().loads(request.cookies.get("rf_guest", ""), max_age=28800)
    except BadSignature:
        pass
    if not payload:
        consume_limit(
            sessions(),
            "guest-workspaces",
            request.client.host if request.client else "unknown",
            20,
            3600,
        )
        token = uuid4().hex[:12].upper()
        workspace = "guest-" + token
        from resolveflow.storage.seed import seed_guest_workspace

        with sessions().begin() as s:
            customer = seed_guest_workspace(s, workspace, token)
        payload = {"workspace": workspace, "customer": customer, "visitor": uuid4().hex}
    old_session = None
    try:
        old_session = (
            signer().loads(request.cookies.get("rf_session", ""), max_age=28800).get("session_id")
        )
    except BadSignature:
        pass
    response = set_session(
        body.role,
        f"visitor-{payload['visitor']}-{body.role}",
        payload["workspace"],
        [payload["customer"]],
        old_session,
    )
    response.set_cookie(
        "rf_guest",
        signer().dumps(payload),
        httponly=True,
        secure=cfg.cookie_secure,
        samesite="strict",
        max_age=28800,
    )
    return response


@app.get("/api/v1/auth/me")
def me(request: Request, scope=Depends(identity)):
    data = signer().loads(request.cookies["rf_session"], max_age=28800)
    return {
        "role": scope.role,
        "csrf": data["csrf"],
        "customers": scope.customers,
        "actor": scope.actor,
        "workspace": scope.workspace,
        "guest": scope.workspace.startswith("guest-"),
        "demo": get_settings().demo_mode,
        "provider_enabled": get_settings().provider_enabled,
    }


@app.post("/api/v1/auth/logout")
def logout(request: Request, scope=Depends(identity)):
    with sessions().begin() as s:
        active = s.get(AuthSession, request.state.session_id)
        active.revoked = True
    response = JSONResponse({"ok": True})
    response.delete_cookie("rf_session")
    return response


class Facts(Strict):
    order_id: str | None = Field(None, min_length=1, max_length=100)
    damage_description: str | None = Field(None, min_length=1, max_length=1000)
    damage_reported_at: str | None = None
    photo_reviewed: bool | None = None
    action: str | None = Field(None, pattern="^(refund|replacement|cancellation|escalation)$")
    amount_minor: int | None = Field(None, ge=0, le=100000000)
    quantity: int | None = Field(None, ge=0, le=100)
    currency: str | None = Field(None, pattern="^[A-Z]{3}$")

    @field_validator("damage_reported_at")
    @classmethod
    def timestamp(cls, value):
        return instant(value).isoformat() if value else value


class CreateRun(Strict):
    customer_id: str = Field(min_length=1, max_length=100)
    message: str = Field(min_length=1, max_length=4000)
    mode: str = Field("baseline", pattern="^(fixture|baseline|provider)$")
    idempotency_key: str = Field(min_length=8, max_length=100)
    facts: Facts = Field(default_factory=Facts)


def public_run(s, run, effects=None):
    if effects is None:
        effects = list(s.scalars(select(Effect).where(Effect.run_id == run.id)))
    result = {
        k: v for k, v in record(run).items() if k not in ("request_hash", "state", "request_key")
    }
    result["committed_effects"] = [record(e) for e in effects]
    result["next_actions"] = {
        "awaiting_information": ["clarify", "cancel"],
        "awaiting_approval": ["review", "cancel"],
        "queued": ["cancel"],
        "running": ["cancel"],
        "recovering": ["cancel"],
        "failed": ["reinvestigate"],
        "escalated": ["reinvestigate"],
        "cancelled": ["reinvestigate"],
    }.get(run.status, [])
    result["timing"] = run_timing_summary(run)
    return result


@app.post("/api/v1/runs", status_code=201)
def create_run(body: CreateRun, scope=Depends(identity)):
    scope.customer(body.customer_id)
    if body.mode == "provider" and not get_settings().provider_enabled:
        raise DomainError(
            "provider_unavailable",
            "Configure a free/local provider before selecting live mode",
            503,
        )
    payload = body.model_dump(exclude={"idempotency_key"})
    hash_ = canonical(payload)
    factory = sessions()
    consume_limit(factory, "submissions", scope.actor, 15)
    if body.mode == "provider" or scope.workspace.startswith("guest-"):
        consume_limit(
            factory,
            "model-runs",
            scope.workspace,
            12 if scope.workspace.startswith("guest-") else 60,
            3600,
        )
    try:
        with factory.begin() as s:
            # Serialize admission, including the deduplication read, through commit.
            s.execute(text("SELECT pg_advisory_xact_lock(737811, 1)"))
            existing = s.scalar(
                select(Run).where(
                    Run.workspace == scope.workspace,
                    Run.actor == scope.actor,
                    Run.request_key == body.idempotency_key,
                )
            )
            if existing:
                if existing.request_hash != hash_:
                    raise DomainError("conflict", "Idempotency key reused with a different request")
                return public_run(s, existing)
            customer = s.get(Customer, body.customer_id)
            if not customer or customer.workspace != scope.workspace:
                raise DomainError("not_found", "Customer not found", 404)
            pending = s.scalar(
                select(func.count()).select_from(Job).where(Job.status.in_(("queued", "running")))
            )
            if pending >= get_settings().max_pending_runs:
                raise DomainError(
                    "rate_limited", "Investigation queue is full. Please try again shortly.", 429
                )
            run = Run(
                workspace=scope.workspace,
                actor=scope.actor,
                customer_id=body.customer_id,
                request_key=body.idempotency_key,
                request_hash=hash_,
                request=body.message,
                mode=body.mode,
                facts=body.facts.model_dump(exclude_none=True),
                state={},
            )
            s.add(run)
            s.flush()
            enqueue(s, run)
            event(s, run.id, "submitted", {"mode": run.mode, "simulated": True})
            return public_run(s, run)
    except IntegrityError:
        with factory() as s:
            existing = s.scalar(
                select(Run).where(
                    Run.workspace == scope.workspace,
                    Run.actor == scope.actor,
                    Run.request_key == body.idempotency_key,
                )
            )
            if existing and existing.request_hash == hash_:
                return public_run(s, existing)
        raise DomainError("conflict", "Conflicting concurrent submission") from None


@app.get(
    "/api/v1/updates",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
def stream_updates(request: Request, scope=Depends(identity)):
    return StreamingResponse(
        updates(request, sessions(), scope),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no"},
    )


@app.get("/api/v1/runs")
def list_runs(
    limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0), scope=Depends(identity)
):
    with sessions()() as s:
        runs = s.scalars(
            select(Run)
            .where(Run.workspace == scope.workspace, Run.customer_id.in_(scope.customers))
            .order_by(Run.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        page = list(runs)
        grouped: dict[str, list[Effect]] = {r.id: [] for r in page}
        if page:
            for effect in s.scalars(select(Effect).where(Effect.run_id.in_(grouped.keys()))):
                grouped[effect.run_id].append(effect)
        return {
            "items": [public_run(s, r, grouped[r.id]) for r in page],
            "limit": limit,
            "offset": offset,
        }


@app.get("/api/v1/runs/{run_id}")
def inspect_run(run_id: str, scope=Depends(identity)):
    with sessions()() as s:
        run = scoped_run(s, scope, run_id)
        result = public_run(s, run)
        result["observations"] = run.state.get("observations", [])
        result["proposal"] = record(s.get(Proposal, run.proposal_id)) if run.proposal_id else None
        result["cases"] = [record(c) for c in s.scalars(select(Case).where(Case.run_id == run.id))]
        return result


@app.get("/api/v1/runs/{run_id}/events")
def events(
    run_id: str,
    after: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=200),
    scope=Depends(identity),
):
    with sessions()() as s:
        scoped_run(s, scope, run_id)
        rows = list(
            s.scalars(
                select(Event)
                .where(Event.run_id == run_id, Event.id > after)
                .order_by(Event.id)
                .limit(limit)
            )
        )
        return {
            "items": [
                {
                    "id": e.id,
                    "kind": e.kind,
                    "created_at": e.created_at.isoformat(),
                    "data": e.data
                    if e.kind not in ("tool_result", "provider_call")
                    else {"name": e.data.get("name"), "code": e.data.get("code")},
                }
                for e in rows
            ],
            "next_cursor": rows[-1].id if rows else after,
        }


@app.get("/api/v1/runs/{run_id}/trace")
def trace(run_id: str, scope=Depends(identity)):
    scope.require("developer")
    with sessions()() as s:
        run = scoped_run(s, scope, run_id)
        return {
            "mode": run.mode,
            "state": run.state,
            "events": [
                record(e)
                for e in s.scalars(select(Event).where(Event.run_id == run.id).order_by(Event.id))
            ],
        }


class Clarify(Strict):
    facts: Facts
    idempotency_key: str = Field(min_length=8, max_length=100)


@app.post("/api/v1/runs/{run_id}/clarification")
def clarify(run_id: str, body: Clarify, scope=Depends(identity)):
    from resolveflow.storage.models import Operation

    with sessions().begin() as s:
        run = scoped_run(s, scope, run_id, lock=True)
        op_id = f"clarify:{run.id}:{body.idempotency_key}"
        hash_ = canonical(body.facts.model_dump(exclude_none=True))
        prior = s.get(Operation, op_id)
        if prior:
            if prior.request_hash != hash_:
                raise DomainError("conflict", "Clarification key changed payload")
            return public_run(s, run)
        if run.status != "awaiting_information" or not run.clarification:
            raise DomainError("conflict", "Run is not awaiting information")
        supplied = body.facts.model_dump(exclude_none=True)
        required = set(run.clarification["fields"])
        if not supplied or not set(supplied).issubset(required):
            raise DomainError("invalid_arguments", "Supply only the requested facts", 422)
        run.facts = {**run.facts, **supplied}
        run.clarification = None
        s.add(
            Operation(
                id=op_id,
                run_id=run.id,
                workspace=scope.workspace,
                request_hash=hash_,
                kind="clarification",
                result={"accepted": True},
            )
        )
        event(s, run.id, "clarification_received", {"fields": list(supplied)})
        enqueue(s, run)
        return public_run(s, run)


class Decision(Strict):
    decision: str = Field(pattern="^(approve|reject)$")
    expected_revision: int = Field(ge=1)
    expected_hash: str = Field(pattern="^[a-f0-9]{64}$")


@app.post("/api/v1/proposals/{proposal_id}/decision")
def approval(proposal_id: str, body: Decision, scope=Depends(identity)):
    with sessions().begin() as s:
        value = decide(
            s, scope, proposal_id, body.decision, body.expected_revision, body.expected_hash
        )
        s.flush()
        return record(value)


@app.get("/api/v1/proposals")
def proposals(scope=Depends(identity)):
    with sessions()() as s:
        rows = s.scalars(
            select(Proposal)
            .join(Run, Run.id == Proposal.run_id)
            .where(Run.workspace == scope.workspace, Run.customer_id.in_(scope.customers))
            .order_by(Proposal.id)
            .limit(100)
        )
        return {"items": [record(p) for p in rows]}


@app.get("/api/v1/proposals/{proposal_id}")
def proposal_detail(proposal_id: str, scope=Depends(identity)):
    with sessions()() as s:
        p = s.get(Proposal, proposal_id)
        if not p:
            raise DomainError("not_found", "Proposal not found", 404)
        scoped_run(s, scope, p.run_id)
        return record(p)


@app.get("/api/v1/proposals/{proposal_id}/estimate")
def refund_estimate(proposal_id: str, scope=Depends(identity)):
    proposal = proposal_detail(proposal_id, scope)
    payload = proposal["payload"]
    if proposal["payload_hash"] != canonical(payload):
        raise DomainError("conflict", "Proposal integrity check failed")
    if payload["action"] != "refund" or payload["currency"] != "INR":
        raise DomainError("invalid_arguments", "Only INR refunds have estimates", 422)
    return reference_rates.estimate(payload["amount_minor"])


@app.post("/api/v1/runs/{run_id}/cancel")
def cancel(run_id: str, scope=Depends(identity)):
    with sessions().begin() as s:
        run = scoped_run(s, scope, run_id, lock=True)
        if run.status in TERMINAL:
            if run.status == "cancelled":
                return public_run(s, run)
            raise DomainError("conflict", "Run is already terminal")
        job = s.scalar(select(Job).where(Job.run_id == run.id).with_for_update())
        run.status, job.status, job.owner = "cancelled", "completed", None
        job.stage, job.lease_until, run.updated_at = "cancelled", None, now()
        run.final = final_for(
            s,
            run,
            "cancelled",
            "Cancelled. Any previously committed effects remain in the sandbox ledger.",
        )
        event(s, run.id, "cancelled", {})
        return public_run(s, run)


@app.post("/api/v1/runs/{run_id}/retry")
def retry(run_id: str, scope=Depends(identity)):
    scope.require("developer")
    with sessions().begin() as s:
        run = scoped_run(s, scope, run_id, lock=True)
        job = s.scalar(select(Job).where(Job.run_id == run.id).with_for_update())
        if not can_retry(run, job):
            raise DomainError("conflict", "This failure is not eligible for retry")
        event(s, run.id, "retry_requested", {"actor": scope.actor, "attempt": job.attempts})
        run.final = {}
        enqueue(s, run)
        return public_run(s, run)


class Reinvestigate(Strict):
    use_rules: bool = False
    idempotency_key: str = Field(min_length=8, max_length=100)
    facts: Facts = Field(default_factory=Facts)


@app.post("/api/v1/runs/{run_id}/reinvestigate", status_code=201)
def reinvestigate(run_id: str, body: Reinvestigate, scope=Depends(identity)):
    consume_limit(sessions(), "submissions", scope.actor, 15)
    consume_limit(
        sessions(),
        "model-runs",
        scope.workspace,
        12 if scope.workspace.startswith("guest-") else 60,
        3600,
    )
    with sessions().begin() as s:
        s.execute(text("SELECT pg_advisory_xact_lock(737811, 1)"))
        previous = scoped_run(s, scope, run_id, lock=True)
        request_key = "restart:" + canonical({"run": run_id, "key": body.idempotency_key})
        hash_ = canonical(
            {
                "run": run_id,
                "facts": body.facts.model_dump(exclude_none=True),
                **({"use_rules": True} if body.use_rules else {}),
            }
        )
        existing = s.scalar(
            select(Run).where(
                Run.workspace == scope.workspace,
                Run.actor == scope.actor,
                Run.request_key == request_key,
            )
        )
        if existing:
            if existing.request_hash != hash_:
                raise DomainError("conflict", "Restart key reused with different facts")
            return public_run(s, existing)
        if s.scalar(select(Effect.id).where(Effect.run_id == previous.id).limit(1)):
            raise DomainError(
                "conflict",
                "This investigation already committed an effect; inspect the ledger before starting another request",
            )
        proposal = s.get(Proposal, previous.proposal_id) if previous.proposal_id else None
        expired = proposal and proposal.status == "pending" and proposal.expires_at <= now()
        if previous.status not in ("failed", "escalated", "cancelled") and not expired:
            raise DomainError(
                "conflict",
                "Only failed, escalated, cancelled or expired investigations can be restarted",
            )
        pending = s.scalar(
            select(func.count()).select_from(Job).where(Job.status.in_(("queued", "running")))
        )
        if pending >= get_settings().max_pending_runs:
            raise DomainError(
                "rate_limited", "Investigation queue is full. Please try again shortly.", 429
            )
        if expired and proposal:
            proposal.status = "expired"
            previous.status = "escalated"
            job = s.scalar(select(Job).where(Job.run_id == previous.id).with_for_update())
            job.status, job.owner, job.lease_until = "completed", None, None
        run = Run(
            workspace=scope.workspace,
            actor=scope.actor,
            customer_id=previous.customer_id,
            request_key=request_key,
            request_hash=hash_,
            request=previous.request,
            mode="baseline" if body.use_rules else previous.mode,
            facts={**previous.facts, **body.facts.model_dump(exclude_none=True)},
            state={},
        )
        s.add(run)
        s.flush()
        enqueue(s, run)
        event(s, previous.id, "reinvestigated", {"new_run_id": run.id})
        event(s, run.id, "submitted", {"mode": run.mode, "previous_run_id": previous.id})
        return public_run(s, run)


@app.get("/api/v1/sandbox")
def sandbox(scope=Depends(identity)):
    with sessions()() as s:
        run_ids = select(Run.id).where(
            Run.workspace == scope.workspace, Run.customer_id.in_(scope.customers)
        )
        return {
            "customers": [
                record(c)
                for c in s.scalars(
                    select(Customer).where(
                        Customer.workspace == scope.workspace, Customer.id.in_(scope.customers)
                    )
                )
            ],
            "orders": [
                record(o)
                for o in s.scalars(
                    select(Order).where(
                        Order.workspace == scope.workspace, Order.customer_id.in_(scope.customers)
                    )
                )
            ],
            "cases": [record(c) for c in s.scalars(select(Case).where(Case.run_id.in_(run_ids)))],
            "effects": [
                record(e) for e in s.scalars(select(Effect).where(Effect.run_id.in_(run_ids)))
            ],
            "policies": [
                record(p)
                for p in s.scalars(select(Policy))
                if scope.workspace.startswith("guest-") or p.id != "POL-GUEST"
            ],
            "simulated": True,
        }


@app.get("/api/v1/sandbox/orders/{order_id}")
def order_detail(order_id: str, scope=Depends(identity)):
    with sessions()() as s:
        return record(authorized_order(s, scope, order_id))


@app.get("/api/v1/cases/{case_id}")
def case_detail(case_id: str, scope=Depends(identity)):
    with sessions()() as s:
        case = s.get(Case, case_id)
        if not case:
            raise DomainError("not_found", "Case not found", 404)
        scoped_run(s, scope, case.run_id)
        return record(case)


@app.get("/api/v1/evaluations")
def evaluations(scope=Depends(identity)):
    scope.require("developer")
    import json

    path = Path("docs/evidence/evaluation-v2.json")
    if not path.exists():
        path = Path("data/sample/reference-evaluation.json")
    return {
        "items": [json.loads(path.read_text())] if path.exists() else [],
        "note": "Saved regression results for synthetic cases. The rules suite runs without a model.",
    }


@app.get("/api/v1/metrics")
def metrics(scope=Depends(identity)):
    scope.require("developer")
    with sessions()() as s:
        ids = select(Run.id).where(
            Run.workspace == scope.workspace, Run.customer_id.in_(scope.customers)
        )
        return {
            "operations": operational_metrics(s, ids),
            "telemetry": telemetry_dashboard(s, ids),
            "queue": {
                status: count
                for status, count in s.execute(
                    select(Job.status, func.count()).where(Job.run_id.in_(ids)).group_by(Job.status)
                )
            },
            "runs": {
                status: count
                for status, count in s.execute(
                    select(Run.status, func.count()).where(Run.id.in_(ids)).group_by(Run.status)
                )
            },
            "events": {
                kind: count
                for kind, count in s.execute(
                    select(Event.kind, func.count())
                    .where(Event.run_id.in_(ids))
                    .group_by(Event.kind)
                )
            },
        }


@app.get("/api/v1/metrics/requests")
def request_metrics(
    limit: int = Query(50, ge=1, le=200),
    mode: str | None = Query(None, pattern="^(fixture|baseline|provider)$"),
    scope=Depends(identity),
):
    scope.require("developer")
    with sessions()() as s:
        ids = select(Run.id).where(
            Run.workspace == scope.workspace, Run.customer_id.in_(scope.customers)
        )
        return telemetry_dashboard(s, ids, limit=limit, mode=mode)


@app.get("/api/v1/sample")
def sample():
    return {
        "read_only": True,
        "mode": "fixture",
        "fictional": True,
        "example": {
            "request": "My lamp arrived damaged",
            "steps": [
                "inspect assigned order",
                "check policy",
                "collect damage evidence",
                "propose replacement",
                "supervisor approval",
                "simulated ledger effect",
            ],
        },
    }
