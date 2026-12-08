"""Write a heartbeat around every invocation of a scheduled route.

Amoeba had four scheduled routes and no record that any of them had ever been
called, which is how Gmail sync could stop for forty days with 237 messages
waiting and every screen still looking healthy. `services/scheduled_jobs.py`
holds the registry and the write; this is what makes the write happen.

**Why middleware rather than a line in each route.** Three of the four routes
live in `api/v1/endpoints/connectors.py` and one in `agent_tasks.py`, and the
observation that caused this feature is that the thing you forget is the thing
that tells you. A route is where a heartbeat gets forgotten: by the next route
added, by a refactor that moves the commit, by an early `return` on a branch
nobody tested. Here it is structural — a job is instrumented by being in
`SCHEDULED_JOBS` with its real method and path, and the heartbeat is written in
a `finally`, so no shape a route takes can skip it. It also keeps the scheduled
routes themselves untouched, which matters while they are being extended.

**What is recorded.** Exactly one row per invocation, written after the
response is on its way out: when it started, when it finished, whether it
succeeded, counts pulled out of its own response body, and the failure's words
when it failed. Both paths, always.

**What is not recorded.** An invocation that was never authorised. The
scheduler routes are open to the internet and fail closed, so anybody can make
one answer 401 or "not configured" all day; turning that into rows would let a
stranger fill the table and bury the real history. Those two refusals are
skipped and nothing else is.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from amoeba_api.services import scheduled_jobs

logger = logging.getLogger(__name__)

#: Response bodies here are a handful of counts. Collect enough to parse that
#: and stop: the summary is not worth buffering a large payload for, and a
#: middleware that grows with the response is a middleware with a memory bug
#: waiting for one.
_BODY_CAP = 64 * 1024

#: Statuses that mean "the caller was not entitled to run this", so there was
#: no invocation to record. 403 is not raised by `_scheduler_auth` today and is
#: included because any future gate on these routes would use it.
_UNAUTHENTICATED = frozenset({401, 403})

#: The problem type `connectors._not_configured` raises when the deployment has
#: no scheduler token. It is an authentication refusal wearing a 503, reachable
#: by anyone, and the screen reports "not configured" from the setting itself —
#: so it is skipped for the same reason a 401 is, and no other 503 is.
_NOT_CONFIGURED_TYPE = "scheduler-not-configured"


def _should_record(status: int, body: bytes) -> bool:
    if status in _UNAUTHENTICATED:
        return False
    if status != 503:
        return True
    return _problem_type(body) != _NOT_CONFIGURED_TYPE


def _problem_type(body: bytes) -> str | None:
    """The trailing segment of a problem response's `type`, or None."""
    payload = _parsed(body)
    kind = payload.get("type") if isinstance(payload, dict) else None
    return kind.rstrip("/").rsplit("/", 1)[-1] if isinstance(kind, str) else None


def _parsed(body: bytes) -> Any:
    if not body:
        return None
    try:
        return json.loads(body)
    except (ValueError, UnicodeDecodeError):
        # A truncated or non-JSON body is not a reason to lose the heartbeat;
        # the run is still recorded, just without counts.
        return None


def _error_text(status: int, body: bytes, raised: BaseException | None) -> str | None:
    """What went wrong, in the most specific words available."""
    if raised is not None:
        return f"{type(raised).__name__}: {raised}"
    if status < 400:
        return None
    payload = _parsed(body)
    if isinstance(payload, dict):
        for key in ("detail", "title"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return f"HTTP {status}: {value.strip()}"
    return f"HTTP {status}"


class AutomationHeartbeatMiddleware:
    """Record each scheduled-route invocation on `amoeba.scheduled_job_runs`."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        job = scheduled_jobs.job_for_route(
            scope.get("method", ""), scope.get("path", "") or ""
        )
        if job is None:
            await self.app(scope, receive, send)
            return

        status = 500
        chunks: list[bytes] = []
        collected = 0

        async def capture(message: Message) -> None:
            nonlocal status, collected
            if message["type"] == "http.response.start":
                status = int(message["status"])
            elif message["type"] == "http.response.body":
                chunk = message.get("body", b"") or b""
                if collected < _BODY_CAP:
                    chunks.append(chunk[: _BODY_CAP - collected])
                    collected += len(chunk)
            await send(message)

        started_at = datetime.now(UTC)
        raised: BaseException | None = None
        try:
            await self.app(scope, receive, capture)
        except BaseException as exc:  # noqa: BLE001 - recorded, then re-raised
            raised = exc
            raise
        finally:
            # In a `finally` so the heartbeat is written whether the route
            # returned, returned a 500, or raised straight past us.
            await self._write(scope, job, started_at, status, b"".join(chunks), raised)

    async def _write(
        self,
        scope: Scope,
        job: scheduled_jobs.ScheduledJob,
        started_at: datetime,
        status: int,
        body: bytes,
        raised: BaseException | None,
    ) -> None:
        if raised is None and not _should_record(status, body):
            return
        app = scope.get("app")
        database = getattr(getattr(app, "state", None), "database", None)
        if database is None:
            # Before the lifespan has built the database, or in a test app that
            # never did. Nothing to write to, and the job did not run either.
            logger.warning(
                "scheduled_jobs.no-database-for-heartbeat", extra={"job_key": job.key}
            )
            return
        ok = raised is None and 200 <= status < 400
        await scheduled_jobs.record_in_own_transaction(
            database.session_factory,
            job_key=job.key,
            started_at=started_at,
            finished_at=datetime.now(UTC),
            ok=ok,
            summary=scheduled_jobs.summarise(_parsed(body)) if ok else {},
            error=_error_text(status, body, raised),
            request_id=_request_id(scope),
        )


def _request_id(scope: Scope) -> str | None:
    """The id `RequestContextMiddleware` assigned, which backs `request.state`.

    This middleware sits inside that one, so by now the id is in `scope["state"]`
    — a plain dict, not an object. The header is the fallback for an app that
    mounted this without the request-context middleware, as a test might.
    """
    state = scope.get("state")
    if isinstance(state, dict) and isinstance(state.get("request_id"), str):
        return state["request_id"]
    for key, value in scope.get("headers") or ():
        if key == b"x-request-id":
            return value.decode("latin-1")
    return None
