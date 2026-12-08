"""Routes for the Amoeba connectors domain — Gmail OAuth, webhook, inbox, reminders."""

import base64
import hmac
import json
import logging
import ssl
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

import certifi
import jwt
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    Header,
    Query,
    Request,
    Response,
    status,
)
from fastapi.responses import JSONResponse
from jwt import PyJWKClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import (
    BusinessAccess,
    establish_tenant_context,
    establish_worker_context,
    get_tenant_business_access,
)
from amoeba_api.auth.claims import ASYMMETRIC_ALGORITHMS, Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.config import Settings
from amoeba_api.core.errors import ApplicationError, problem_responses
from amoeba_api.db.connection import Database
from amoeba_api.db.dependencies import get_database, get_session
from amoeba_api.schemas.common import DataResponse
from amoeba_api.schemas.connectors import (
    EmailInboxItem,
    GmailAuthUrl,
    GmailConnection,
    GmailSyncHealth,
    ScanAllResult,
    SchedulerStatus,
    StripeConnectRequest,
    StripeConnection,
    GmailSenderTrust,
    InboxItemApprove,
    InboxList,
    ReminderResult,
    ScanResult,
    WatchRenewalResult,
)
from amoeba_api.services import (
    deployment_settings,
    gmail_auth,
    gmail_classifier,
    scheduled_job_settings,
    scheduled_work,
)
from amoeba_api.services import stripe_connection

logger = logging.getLogger(__name__)
router = APIRouter()


# ── Machine-to-machine authentication ─────────────────────────────────────────
#
# Two callers reach this router without a user session: Cloud Scheduler (the
# renew-watches and send-reminders cron jobs) and Google Cloud Pub/Sub (the
# Gmail push webhook). Both were effectively open.
#
# `send-reminders` iterates every business with an active Gmail connection and
# mails every customer on file from the owner's mailbox, so "open" here is not
# an information leak — it is an outbound-mail capability handed to anyone who
# can reach the URL.

_GOOGLE_CERTS_URL = "https://www.googleapis.com/oauth2/v3/certs"
#: Google's OIDC `iss` is documented in both forms.
_GOOGLE_ISSUERS = frozenset({"https://accounts.google.com", "accounts.google.com"})


def _unauthorized(detail: str) -> ApplicationError:
    return ApplicationError(
        status_code=401,
        problem_type="unauthorized",
        title="Unauthorized",
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _not_configured(detail: str) -> ApplicationError:
    return ApplicationError(
        status_code=503,
        problem_type="scheduler-not-configured",
        title="Endpoint not configured",
        detail=detail,
    )


def _bearer_value(authorization: str) -> str:
    """Return the credential from an `Authorization` header, or ``""``.

    Parsed as scheme + value rather than compared as one string, so
    ``"bearer <token>"`` and stray whitespace behave predictably instead of
    silently failing (or, with an empty secret, silently succeeding).
    """
    scheme, _, value = (authorization or "").strip().partition(" ")
    if scheme.lower() != "bearer":
        return ""
    return value.strip()


def _shared_secret(settings: Settings) -> str:
    return settings.google_scheduler_token.get_secret_value().strip()


def _verify_shared_secret(settings: Settings, presented: str) -> None:
    """Fail closed when no secret is configured; constant-time compare when it is.

    The previous implementation built ``f"Bearer {secret}"`` and compared the
    whole header. With `AMOEBA_GOOGLE_SCHEDULER_TOKEN` unset — which is how
    this has always been deployed — the expected header was the literal
    ``"Bearer "``, which any caller can send. An empty secret must never be
    turned into an expected value; it means the endpoint is not configured and
    cannot be authorized at all.
    """
    expected = _shared_secret(settings)
    if not expected:
        raise _not_configured(
            "AMOEBA_GOOGLE_SCHEDULER_TOKEN is not configured, so this endpoint "
            "cannot authenticate its caller and refuses to run."
        )
    if not presented or not hmac.compare_digest(presented, expected):
        raise _unauthorized("Invalid or missing scheduler token.")


def _not_run(payload: dict) -> JSONResponse:
    """A scheduled route's answer when it did not run: 200, so no scheduler retries.

    `payload` is `scheduled_job_settings.scheduled_route`'s — paused, or
    already running. A `JSONResponse` rather than the route's result model,
    which describes work that was not done. The heartbeat middleware records
    the body; the route writes nothing itself.
    """
    return JSONResponse(status_code=200, content={"data": payload})


def _scheduler_auth(request: Request, authorization: str = Header(default="")) -> None:
    _verify_shared_secret(request.app.state.settings, _bearer_value(authorization))


async def _pubsub_audience(session: AsyncSession, settings: Settings) -> str:
    """The audience Pub/Sub's OIDC token must carry, or `""`.

    A deployment setting rather than environment-only, because the push
    subscription that carries this audience is created long after the API is
    deployed — the same reason the topic is one. The environment still wins.

    This read happens before the webhook assumes the worker role, so it runs as
    whatever role the connection logged in with. That role can read
    `deployment_settings` in every deployment we know of, but "every deployment
    we know of" is not a guarantee, and a push notification must not fail on a
    configuration lookup: Gmail would retry, then give up, and mail would stop
    arriving for a reason no screen could show. A failed read falls back to the
    environment — which is also the only source a deployment that cannot read
    the table could have been using anyway.
    """
    try:
        return await deployment_settings.effective(
            session, "google_pubsub_audience", settings=settings
        )
    except Exception:  # noqa: BLE001 - any read failure degrades, never 500s
        logger.warning("gmail.webhook.audience-read-failed", exc_info=True)
        await session.rollback()
        return str(getattr(settings, "google_pubsub_audience", "") or "").strip()


def _pubsub_jwks_client(request: Request) -> Any:
    """Cache one JWKS client on the app, mirroring `auth/claims.py`."""
    client = getattr(request.app.state, "pubsub_jwks_client", None)
    if client is None:
        ssl_context = ssl.create_default_context(cafile=certifi.where())
        client = PyJWKClient(
            _GOOGLE_CERTS_URL,
            cache_keys=True,
            lifespan=3600,
            timeout=5,
            ssl_context=ssl_context,
        )
        request.app.state.pubsub_jwks_client = client
    return client


def _verify_google_oidc(request: Request, token: str, *, audience: str) -> None:
    """Verify a Pub/Sub push OIDC token against Google's public keys."""
    if not token:
        raise _unauthorized("Missing Pub/Sub OIDC token.")
    try:
        header = jwt.get_unverified_header(token)
        algorithm = header.get("alg")
        if algorithm not in ASYMMETRIC_ALGORITHMS:
            raise jwt.InvalidAlgorithmError("Unsupported signing algorithm")
        signing_key = _pubsub_jwks_client(request).get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=[algorithm],
            audience=audience,
            options={"require": ["exp", "iss", "aud"]},
        )
    except Exception as exc:
        raise _unauthorized("Invalid Pub/Sub OIDC token.") from exc

    if claims.get("iss") not in _GOOGLE_ISSUERS:
        raise _unauthorized("Pub/Sub OIDC token was not issued by Google.")
    if not claims.get("email_verified"):
        raise _unauthorized("Pub/Sub OIDC token has no verified service account.")


async def _pubsub_auth(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    authorization: str = Header(default=""),
) -> None:
    """Authenticate the Gmail push webhook.

    Preferred: the OIDC token Pub/Sub attaches to a push subscription, verified
    against Google's public keys. Fallback: the shared scheduler secret, which
    Pub/Sub can carry either in the `Authorization` header or as a query
    parameter on the push endpoint URL. Both fail closed — an unconfigured
    endpoint is a 503, never an implicit accept.

    The audience is a deployment setting, so finding out which check applies
    now costs one read of `deployment_settings` — cached for half a minute, and
    skipped entirely where the environment sets the audience or where there is
    no encryption key to read a stored one with. No role is assumed for it:
    `0055`'s read policy admits this request's own role, and the webhook body
    establishes the worker context for itself afterwards. The scheduler token
    deliberately stays environment-only: it is the fallback, and a fallback
    that needed the database to be reachable would be no fallback at all.
    """
    settings = request.app.state.settings
    presented = _bearer_value(authorization)

    audience = await _pubsub_audience(session, settings)
    if audience:
        _verify_google_oidc(request, presented, audience=audience)
        return

    if not _shared_secret(settings):
        raise _not_configured(
            "No Gmail push audience is configured — not in "
            "AMOEBA_GOOGLE_PUBSUB_AUDIENCE, not under Settings → Setup — and "
            "AMOEBA_GOOGLE_SCHEDULER_TOKEN is not set either, so the Gmail "
            "webhook cannot authenticate its caller and refuses to run."
        )
    candidate = presented or str(request.query_params.get("token") or "").strip()
    _verify_shared_secret(settings, candidate)


# ── OAuth flow ────────────────────────────────────────────────────────────────

@router.get(
    "/businesses/{business_id}/connectors/gmail/auth-url",
    response_model=DataResponse[GmailAuthUrl],
    tags=["connectors"],
)
async def get_gmail_auth_url(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[GmailAuthUrl]:
    url = await gmail_auth.build_oauth_url(
        session,
        request.app.state.settings,
        business_id=access.business.id,
        profile_id=principal.profile_id,
    )
    # The minted `state` nonce is only usable if it is durable; the callback
    # arrives on a different request and would otherwise find nothing.
    await session.commit()
    return DataResponse(data=GmailAuthUrl(url=url))


@router.get(
    "/connectors/gmail/oauth/callback",
    tags=["connectors"],
    include_in_schema=False,
)
async def gmail_oauth_callback(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    code: Annotated[str, Query(min_length=1, max_length=2048)],
    state: Annotated[str, Query(min_length=1, max_length=gmail_auth.MAX_STATE_LENGTH)],
) -> JSONResponse:
    """Redeem the authorization code. Called server-to-server, never by a browser.

    `/api/gmail/callback` in the Next app is Google's redirect target; it
    `fetch`es this route and then sends the browser to a clean URL. Returning
    JSON rather than a redirect keeps the authorization code out of browser
    history and the `Referer` header, and lets a failure surface as a real
    status instead of being flattened into `?gmail=error`.

    `state` is a single-use nonce. The business and the connecting profile come
    from the row it redeems — never from the request.
    """
    settings = request.app.state.settings
    business_id, profile_id = await gmail_auth.consume_oauth_state(session, state=state)
    await gmail_auth.exchange_code(
        session,
        settings,
        code=code,
        business_id=business_id,
        connected_by_profile_id=profile_id,
    )
    await session.commit()
    return JSONResponse({"status": "connected"})


# ── Connection status + disconnect ────────────────────────────────────────────

@router.get(
    "/businesses/{business_id}/connectors/gmail",
    response_model=DataResponse[GmailConnection | None],
    response_model_exclude_none=True,
    tags=["connectors"],
)
async def get_gmail_connection(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    _principal: Annotated[Principal, Depends(get_principal)],
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[GmailConnection | None]:
    row = await gmail_auth.get_connection_state(session, business_id=access.business.id)
    if row is None:
        return DataResponse(data=None)

    if row["status"] == "active":
        try:
            await gmail_auth.get_valid_access_token(
                session, request.app.state.settings, connection_id=row["id"]
            )
        except Exception as exc:
            # Deliberately broad. This request's only job is to report state, so
            # no failure of the probe may become the response.
            #
            # `except ApplicationError` was too narrow: it catches only what
            # Google expresses as an HTTP status. A refused connection, a read
            # timeout, or a 200 whose body has no `access_token` all escaped it
            # and turned the settings tab into a 500 -- and Google being
            # unreachable is the most common transient failure of the lot.
            #
            # Whatever happened, the row is the authority: a revoked grant has
            # already flipped it to needs_reauth, so re-read and report that now
            # rather than on the next page load; anything else leaves it alone
            # and it still reads active.
            # Level split: an ApplicationError here is Google having a bad
            # minute -- expected, high-volume, WARNING. Anything else is our own
            # code being broken, which is never expected and which this broad
            # catch would otherwise flatten into the same log line as a routine
            # 503.
            logger.log(
                logging.WARNING if isinstance(exc, ApplicationError) else logging.ERROR,
                "Gmail token validation failed while reporting connection status",
                extra={
                    "business_id": str(access.business.id),
                    "problem_type": getattr(exc, "problem_type", type(exc).__name__),
                },
                exc_info=True,
            )
            row = await gmail_auth.get_connection_state(session, business_id=access.business.id)

    # How far behind the inbox is — the question this endpoint used to be silent
    # about. A connection can be `active`, its token minutes old, and its inbox
    # forty days unread; the response said only the first two, so the UI drew a
    # healthy connection above an empty bill list and the user concluded Amoeba
    # was broken. `sync_health` raises nothing, for the same reason the probe
    # above is wrapped: reporting state must not fail with the state.
    health = (
        None
        if row is None
        else await gmail_classifier.sync_health(
            session, request.app.state.settings, connection=row
        )
    )

    # Unconditional, and after the re-read rather than before it: a successful
    # refresh writes a new access token, and a definitive failure writes the
    # needs_reauth transition. Returning early from the branch above would
    # discard whichever of the two just happened.
    await session.commit()
    if row is None:
        return DataResponse(data=None)
    return DataResponse(data=GmailConnection(**row, sync=GmailSyncHealth(**health)))


@router.delete(
    "/businesses/{business_id}/connectors/gmail",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["connectors"],
)
async def disconnect_gmail(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    _principal: Annotated[Principal, Depends(get_principal)],
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Response:
    await gmail_auth.disconnect(session, request.app.state.settings, business_id=access.business.id)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)



# ── Stripe ────────────────────────────────────────────────────────────────────
#
# Key entry rather than Connect OAuth: this is a business connecting its own
# Stripe account to its own books, not a platform acting for third parties.
# The trade-off is that a credential now lives in our database, which is why the
# key is verified before it is stored, encrypted at rest, and never returned.


@router.get(
    "/businesses/{business_id}/connectors/stripe",
    response_model=DataResponse[StripeConnection | None],
    response_model_exclude_none=True,
    tags=["connectors"],
)
async def get_stripe_connection(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    _principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[StripeConnection | None]:
    """The current Stripe connection, or null. Never includes the key."""
    row = await stripe_connection.get_connection(session, business_id=access.business.id)
    return DataResponse(data=StripeConnection(**row) if row is not None else None)


@router.put(
    "/businesses/{business_id}/connectors/stripe",
    response_model=DataResponse[StripeConnection],
    responses=problem_responses([422, 503]),
    tags=["connectors"],
)
async def connect_stripe(
    payload: StripeConnectRequest,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    _principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[StripeConnection]:
    """Verify a Stripe key against Stripe, then store it encrypted.

    PUT rather than POST because connecting is idempotent in the way that
    matters: a business has one Stripe connection, and sending a second key
    replaces the first rather than creating a second one.

    A key that Stripe rejects is never written, so a failed attempt leaves no
    trace of the credential behind.
    """
    row = await stripe_connection.connect(
        session,
        request.app.state.settings,
        business_id=access.business.id,
        api_key=payload.api_key,
    )
    await session.commit()
    return DataResponse(data=StripeConnection(**row))


@router.delete(
    "/businesses/{business_id}/connectors/stripe",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["connectors"],
)
async def disconnect_stripe(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    _principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Response:
    """Forget the key. The row survives for the audit trail; the secret does not."""
    await stripe_connection.disconnect(session, business_id=access.business.id)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ── Pub/Sub webhook ───────────────────────────────────────────────────────────

#: One tumbling minute per `(emailAddress, historyId)` pair. Pub/Sub delivers
#: at-least-once and redelivers quickly, so the same notification arriving twice
#: is normal traffic, not an attack — but processing it twice means a second
#: round of Gmail fetches and Claude calls for the same messages.
_REPLAY_WINDOW_SECONDS = 60

_REPLAY_GUARD_SQL = text("""
    WITH bounds AS (
        SELECT to_timestamp(
            floor(
                extract(epoch FROM now()) / CAST(:window_seconds AS double precision)
            ) * CAST(:window_seconds AS double precision)
        ) AS window_start
    ),
    pruned AS (
        DELETE FROM amoeba.rate_limit_buckets
        WHERE scope_key = CAST(:scope_key AS text)
          AND window_start < (SELECT window_start FROM bounds)
    )
    INSERT INTO amoeba.rate_limit_buckets (scope_key, window_start, request_count)
    SELECT CAST(:scope_key AS text), bounds.window_start, 1 FROM bounds
    ON CONFLICT (scope_key, window_start) DO UPDATE
        SET request_count = amoeba.rate_limit_buckets.request_count + 1,
            updated_at = now()
    RETURNING request_count
""")


async def _is_replayed_notification(
    session: AsyncSession, *, email_address: str, history_id: str
) -> bool:
    """Return True when this exact notification was already seen this minute.

    The counter has to be committed to be worth anything — a rollback later in
    the request would erase the evidence that the work was already scheduled.

    A failure here is deliberately *not* fatal: authentication is the control
    that keeps strangers out, and this guard only saves duplicated work. Losing
    it must not turn every push into a silent no-op.
    """
    scope_key = f"gmail:webhook:{email_address}:{history_id}"[:200]
    try:
        count = (
            await session.execute(
                _REPLAY_GUARD_SQL,
                {"scope_key": scope_key, "window_seconds": _REPLAY_WINDOW_SECONDS},
            )
        ).scalar_one()
        await session.commit()
    except Exception:
        logger.warning(
            "Gmail webhook replay guard unavailable; processing anyway",
            exc_info=True,
        )
        await session.rollback()
        return False
    return int(count) > 1


async def process_gmail_push(
    database: Database,
    settings: Settings,
    *,
    connection_id: UUID,
    business_id: UUID,
    history_id: str,
    last_history_id: str | None,
) -> None:
    """Classify a Gmail push notification on a session this task owns.

    This used to receive the request-scoped `AsyncSession` through
    `BackgroundTasks`. Since FastAPI 0.106 a `yield` dependency is torn down
    *before* background tasks run (this project is on 0.141.1), so the session
    was always closed and its connection already back in the pool by the time
    the task executed. The failure was invisible twice over — a background
    task's exception never reaches the client, and the handler swallowed
    everything at WARNING — which means push-driven classification has never
    once worked in this deployment.

    So: take plain data plus the `Database`, open a fresh session here, and own
    the transaction end to end.
    """
    log_context = {
        "connection_id": str(connection_id),
        "business_id": str(business_id),
        "history_id": history_id,
    }
    async with database.session_factory() as session:
        try:
            # Every authenticated path runs as `amoeba_app` with the tenant set;
            # the push path skipped this entirely and ran as the login role with
            # RLS effectively bypassed.
            await establish_tenant_context(session, business_id)
            before = await _inbox_item_count(session, business_id=business_id)
            await gmail_classifier.process_new_messages(
                session,
                settings,
                connection_id=connection_id,
                business_id=business_id,
                history_id=history_id,
                last_history_id=last_history_id,
            )
            after = await _inbox_item_count(session, business_id=business_id)
            await session.commit()
        except Exception:
            await session.rollback()
            logger.exception("gmail.push.failed", extra=log_context)
            return

    logger.info(
        "gmail.push.processed",
        extra={**log_context, "items_created": max(after - before, 0)},
    )


async def _inbox_item_count(session: AsyncSession, *, business_id: UUID) -> int:
    """Rows landed, so a dead integration is greppable instead of merely quiet."""
    return int(
        (
            await session.execute(
                text(
                    """
                    SELECT count(*) FROM amoeba.email_inbox_items
                    WHERE business_id = :business_id
                    """
                ),
                {"business_id": business_id},
            )
        ).scalar_one()
    )


@router.post(
    "/connectors/gmail/webhook",
    status_code=status.HTTP_200_OK,
    tags=["connectors"],
    include_in_schema=False,
)
async def gmail_pubsub_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    session: Annotated[AsyncSession, Depends(get_session)],
    _auth: None = Depends(_pubsub_auth),
) -> Response:
    """Ack fast, classify in the background.

    An *authenticated* caller always gets 200, even for a payload we cannot
    read — Pub/Sub retries anything else, and a retry storm on a malformed
    message helps nobody. Unauthenticated callers never reach this body: the
    `_pubsub_auth` dependency answers them with 401 (or 503 when the endpoint
    has no credential configured at all).
    """
    try:
        await establish_worker_context(session)
        body = await request.json()
        data_b64 = body.get("message", {}).get("data", "")
        decoded = base64.b64decode(data_b64 + "==").decode("utf-8")
        notification = json.loads(decoded)
        email_address = str(notification.get("emailAddress", ""))
        history_id = str(notification.get("historyId", ""))

        if not email_address or not history_id:
            logger.warning(
                "gmail.push.unprocessable",
                extra={"reason": "missing emailAddress or historyId"},
            )
            return Response(status_code=200)

        if await _is_replayed_notification(
            session, email_address=email_address, history_id=history_id
        ):
            logger.info("gmail.push.replayed", extra={"history_id": history_id})
            return Response(status_code=200)

        row = await gmail_auth.get_connection_by_email(session, gmail_address=email_address)
        if row is None:
            logger.warning(
                "gmail.push.unprocessable",
                extra={"reason": "no active connection for the notified mailbox"},
            )
            return Response(status_code=200)

        background_tasks.add_task(
            process_gmail_push,
            request.app.state.database,
            request.app.state.settings,
            connection_id=row["id"],
            business_id=row["business_id"],
            history_id=history_id,
            last_history_id=row.get("last_history_id"),
        )
    except Exception:
        logger.warning("gmail.push.unprocessable", exc_info=True)

    return Response(status_code=200)


# ── Inbox ─────────────────────────────────────────────────────────────────────


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "req_unknown")


async def _reject_stale_review(
    session: AsyncSession,
    *,
    business_id: UUID,
    item_id: UUID,
    reviewed_amount: Decimal | None,
) -> None:
    """Refuse an approval of an amount the reviewer is no longer looking at.

    Approving an inbox item is the step that turns a model's reading of a
    stranger's email into a payable, so it has to be an approval of a specific
    number rather than of a row id. A manual sync re-extracts rows whose
    amount was incomplete; if one lands between the render and the click, the
    human authorises a figure they never saw. Comparing against the amount
    they had on screen makes that a 409 instead.

    Omitting `reviewed_amount` skips the check, so existing callers keep
    working — but the check is only as good as the client that sends it.
    """
    if reviewed_amount is None:
        return

    current = (await session.execute(text("""
        SELECT extracted_amount FROM amoeba.email_inbox_items
        WHERE id = :id AND business_id = :business_id
    """), {"id": item_id, "business_id": business_id})).scalar_one_or_none()

    if current is None:
        # Absent rows are the approve path's own 404; let it produce that.
        return

    if Decimal(current) != Decimal(reviewed_amount):
        raise ApplicationError(
            status_code=409,
            problem_type="inbox-item-changed",
            title="Inbox item changed",
            detail=(
                f"This item's amount is now {current}, not the {reviewed_amount} "
                "shown when it was reviewed. Reload it and approve the current "
                "values."
            ),
        )


@router.get(
    "/businesses/{business_id}/connectors/gmail/inbox",
    response_model=DataResponse[InboxList],
    tags=["connectors"],
)
async def get_gmail_inbox(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    _principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[InboxList]:
    result = await gmail_classifier.get_inbox_items(session, business_id=access.business.id)
    return DataResponse(data=InboxList(
        pending_review=[EmailInboxItem(**r) for r in result["pending_review"]],
        auto_drafted=[EmailInboxItem(**r) for r in result["auto_drafted"]],
    ))


@router.post(
    "/businesses/{business_id}/connectors/gmail/inbox/{item_id}/approve",
    response_model=DataResponse[EmailInboxItem],
    tags=["connectors"],
    responses=problem_responses([404, 409, 422]),
)
async def approve_inbox_item(
    item_id: UUID,
    payload: InboxItemApprove,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[EmailInboxItem]:
    await _reject_stale_review(
        session,
        business_id=access.business.id,
        item_id=item_id,
        reviewed_amount=payload.reviewed_amount,
    )

    await gmail_classifier.approve_item(
        session,
        business_id=access.business.id,
        item_id=item_id,
        profile_id=principal.profile_id,
        overrides=payload.model_dump(exclude_none=True),
    )

    # Create a draft vendor bill for bill/receipt classifications that have an amount
    item_row = (await session.execute(text("""
        SELECT classification, extracted_vendor, sender_name, sender_email,
               extracted_amount, extracted_currency, extracted_due_date, subject, draft_invoice_id
        FROM amoeba.email_inbox_items WHERE id = :id
    """), {"id": item_id})).mappings().one()

    if (
        item_row["classification"] in ("bill", "receipt")
        and item_row["extracted_amount"] is not None
        and item_row["draft_invoice_id"] is None
    ):
        vendor_name = (
            item_row["extracted_vendor"]
            or item_row["sender_name"]
            or item_row["sender_email"]
        )
        try:
            await gmail_classifier.create_bill_from_inbox_item(
                session,
                access=access,
                principal=principal,
                request_id=_request_id(request),
                item_id=item_id,
                vendor_name=vendor_name,
                amount=item_row["extracted_amount"],
                # The model's currency only if it survived ISO validation.
                # Falling back to a hard-coded "USD" mislabelled every bill for
                # a business that does not trade in dollars; the business's own
                # base currency is the honest default.
                currency=item_row["extracted_currency"] or access.business.base_currency,
                due_date=item_row["extracted_due_date"],
                description=item_row["subject"] or vendor_name,
            )
        except ApplicationError:
            # A financial error from the vendor bill service — no expense
            # account, AP tax that cannot be posted, an unbalanced journal
            # entry. The blanket `except Exception` that used to stand here
            # logged those at WARNING and returned 200, so the caller saw a
            # successful approval and silently got no bill. Correctness
            # failures in the ledger are the caller's problem and must reach
            # the caller.
            raise
        except Exception as exc:
            # Everything else — a driver hiccup, an unexpected shape — still
            # must not cost the human their approval, which is already
            # recorded. The bill can be drafted by hand from the reviewed row.
            logger.warning(
                "gmail.inbox.bill-draft-failed",
                extra={"item_id": str(item_id), "error": str(exc)},
                exc_info=True,
            )

    await session.commit()
    item_row = (await session.execute(text("""
        SELECT * FROM amoeba.email_inbox_items WHERE id = :id
    """), {"id": item_id})).mappings().one()
    return DataResponse(data=EmailInboxItem(**dict(item_row)))


@router.post(
    "/businesses/{business_id}/connectors/gmail/inbox/{item_id}/dismiss",
    response_model=DataResponse[EmailInboxItem],
    tags=["connectors"],
    responses=problem_responses([404]),
)
async def dismiss_inbox_item(
    item_id: UUID,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[EmailInboxItem]:
    await gmail_classifier.dismiss_item(
        session,
        business_id=access.business.id,
        item_id=item_id,
        profile_id=principal.profile_id,
    )
    await session.commit()
    item_row = (await session.execute(text("""
        SELECT * FROM amoeba.email_inbox_items WHERE id = :id
    """), {"id": item_id})).mappings().one()
    return DataResponse(data=EmailInboxItem(**dict(item_row)))


# ── Manual scan ──────────────────────────────────────────────────────────────

@router.post(
    "/businesses/{business_id}/connectors/gmail/scan",
    response_model=DataResponse[ScanResult],
    tags=["connectors"],
    # 429: Gmail throttles a mailbox being read hard, which is ordinary while
    # draining a backlog — it is a "wait a minute", not a broken connection.
    responses=problem_responses([404, 429]),
)
async def scan_gmail_inbox(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    _principal: Annotated[Principal, Depends(get_principal)],
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[ScanResult]:
    row = await gmail_auth.get_connection_by_business(session, business_id=access.business.id)
    if row is None:
        raise ApplicationError(
            status_code=404,
            problem_type="gmail-not-connected",
            title="Gmail not connected",
            detail="No active Gmail connection found for this business.",
        )
    outcome = await gmail_classifier.scan_inbox(
        session,
        request.app.state.settings,
        connection_id=row["id"],
        business_id=access.business.id,
    )
    # The endpoint owns the transaction, matching every other route in this
    # codebase. `scan_inbox` committing a session it did not open is the
    # remaining half of this change and lands with the classifier.
    await session.commit()
    # Everything the scan left behind, not just what it found. A bounded scan
    # that reports only `found` is indistinguishable from a complete one, and on
    # a forty-day backlog that silence is what stopped anyone pressing the
    # button a second time.
    return DataResponse(data=ScanResult(
        found=outcome.found,
        classified=outcome.classified,
        remaining=outcome.remaining,
        unread=outcome.unread,
        complete=outcome.complete,
        synced_through=outcome.synced_through,
    ))


# ── Trusted senders ───────────────────────────────────────────────────────────

@router.get(
    "/businesses/{business_id}/connectors/gmail/trusted-senders",
    response_model=DataResponse[list[GmailSenderTrust]],
    tags=["connectors"],
)
async def get_trusted_senders(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    _principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[list[GmailSenderTrust]]:
    rows = await gmail_classifier.get_trusted_senders(session, business_id=access.business.id)
    return DataResponse(data=[GmailSenderTrust(**r) for r in rows])


@router.delete(
    "/businesses/{business_id}/connectors/gmail/trusted-senders/{trust_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["connectors"],
)
async def revoke_sender_trust(
    trust_id: UUID,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    _principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Response:
    await gmail_classifier.revoke_trust(session, business_id=access.business.id, trust_id=trust_id)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ── Scheduler endpoints ───────────────────────────────────────────────────────

@router.post(
    "/connectors/gmail/renew-watches",
    response_model=DataResponse[WatchRenewalResult],
    tags=["connectors"],
    include_in_schema=False,
)
async def renew_gmail_watches(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    database: Annotated[Database, Depends(get_database)],
    _auth: None = Depends(_scheduler_auth),
) -> DataResponse[WatchRenewalResult] | JSONResponse:
    async with scheduled_job_settings.scheduled_route(
        database.session_factory, "gmail_renew_watches"
    ) as not_run:
        if not_run is not None:
            return _not_run(not_run)
        data = await scheduled_work.renew_gmail_watches(session, request.app.state.settings)
    return DataResponse(data=WatchRenewalResult(**data))


@router.get(
    "/connectors/gmail/scheduler",
    response_model=DataResponse[SchedulerStatus],
    tags=["connectors"],
)
async def get_scheduler_status(
    request: Request,
    _principal: Annotated[Principal, Depends(get_principal)],
) -> DataResponse[SchedulerStatus]:
    """Whether scheduled Gmail sync can run, without revealing how.

    Not scoped to a business: the scheduler secret belongs to the deployment,
    not to any tenant within it. Any signed-in user may learn whether automatic
    sync is switched on, which is the same thing they would infer from watching
    the inbox fill or not fill. Nothing here discloses the token.
    """
    configured = bool(_shared_secret(request.app.state.settings))
    return DataResponse(
        data=SchedulerStatus(
            configured=configured, scan_path="/v1/connectors/gmail/scan-all"
        )
    )


@router.post(
    "/connectors/gmail/scan-all",
    response_model=DataResponse[ScanAllResult],
    tags=["connectors"],
    include_in_schema=False,
)
async def scan_all_gmail_inboxes(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    database: Annotated[Database, Depends(get_database)],
    _auth: None = Depends(_scheduler_auth),
) -> DataResponse[ScanAllResult] | JSONResponse:
    """Scan every connected mailbox from its own watermark.

    The polling half of Gmail sync. Push tells us about mail that arrives while
    a watch is alive; this catches everything else — the gap after a watch
    lapses, the backlog on a mailbox connected today, and every message that
    arrived while the service was down.

    Cheap to run often: each connection resumes from `inbox_synced_through`, so
    a quiet mailbox costs one Gmail list call and no model calls at all.
    """
    async with scheduled_job_settings.scheduled_route(
        database.session_factory, "gmail_scan_all"
    ) as not_run:
        if not_run is not None:
            return _not_run(not_run)
        data = await scheduled_work.scan_all_gmail_inboxes(session, request.app.state.settings)
    return DataResponse(data=ScanAllResult(**data))


@router.post(
    "/connectors/gmail/send-reminders",
    response_model=DataResponse[ReminderResult],
    tags=["connectors"],
    include_in_schema=False,
)
async def send_gmail_reminders(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    database: Annotated[Database, Depends(get_database)],
    _auth: None = Depends(_scheduler_auth),
) -> DataResponse[ReminderResult] | JSONResponse:
    async with scheduled_job_settings.scheduled_route(
        database.session_factory, "gmail_send_reminders"
    ) as not_run:
        if not_run is not None:
            return _not_run(not_run)
        data = await scheduled_work.send_gmail_reminders(session, request.app.state.settings)
    return DataResponse(data=ReminderResult(**data))
