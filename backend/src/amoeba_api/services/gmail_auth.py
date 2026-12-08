"""Gmail OAuth flow, token management, and Pub/Sub watch registration."""

import logging
import secrets
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode
from uuid import UUID

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.core.config import Settings
from amoeba_api.core.errors import ApplicationError
from amoeba_api.services import deployment_settings, secrets as token_secrets

logger = logging.getLogger(__name__)

_OAUTH_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_TOKEN_URL = "https://oauth2.googleapis.com/token"
_REVOKE_URL = "https://oauth2.googleapis.com/revoke"
_GMAIL_WATCH_URL = "https://gmail.googleapis.com/gmail/v1/users/me/watch"
_GMAIL_WATCH_STOP_URL = "https://gmail.googleapis.com/gmail/v1/users/me/watch/stop"
_GMAIL_PROFILE_URL = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
_SCOPES = "https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/gmail.send"

#: How long a minted `state` nonce stays redeemable. Google's consent screen is
#: interactive but not slow; ten minutes is generous and bounds the window in
#: which a leaked nonce is worth anything.
OAUTH_STATE_TTL_MINUTES = 10

#: Nonces this old can never be redeemed again, so minting a new one prunes
#: them. Kept well above the TTL so a support question about a failed connect
#: can still be answered from the table.
_OAUTH_STATE_PRUNE_HOURS = 24

#: `secrets.token_urlsafe(32)` is 43 characters; nothing longer is ours.
MAX_STATE_LENGTH = 128

#: Explicit bound on the token refresh. httpx already defaults to 5s per phase,
#: so nothing here ever hung indefinitely -- but that bound was implicit, and a
#: default is not a decision. A refresh is one small POST to Google, and the
#: status endpoint performs one while a user waits on the settings tab, so the
#: budget is set here rather than inherited.
_TOKEN_REFRESH_TIMEOUT_SECONDS = 3.0


async def redirect_uri(session: AsyncSession, settings: Settings) -> str:
    """The callback Google must be told about, and be sent people back to.

    Derived from the public app URL, which a self-hoster may have entered on the
    Setup screen rather than given to the environment — hence the session.
    """
    base = await deployment_settings.effective(
        session, "frontend_url", settings=settings
    )
    return f"{base.rstrip('/')}/api/gmail/callback"


async def _google_client(
    session: AsyncSession, settings: Settings
) -> tuple[str, str]:
    """The OAuth client id and secret, or an error naming the missing one.

    This is the function the incident was about. With no
    `AMOEBA_GOOGLE_CLIENT_ID`, `client_id=` went to Google empty and Google
    answered "Access blocked: Authorization Error — Missing required parameter:
    client_id", which says nothing about Amoeba and nothing about what to do.
    Nothing empty leaves here now.
    """
    client_id = await deployment_settings.effective(
        session, "google_client_id", settings=settings
    )
    if not client_id:
        raise deployment_settings.not_configured(
            "google_client_id",
            problem_type="google-oauth-not-configured",
            title="Google is not configured",
            also="No request was sent to Google.",
        )
    client_secret = await deployment_settings.effective(
        session, "google_client_secret", settings=settings
    )
    if not client_secret:
        raise deployment_settings.not_configured(
            "google_client_secret",
            problem_type="google-oauth-not-configured",
            title="Google is not configured",
            also="No request was sent to Google.",
        )
    return client_id, client_secret


async def build_oauth_url(
    session: AsyncSession,
    settings: Settings,
    *,
    business_id: UUID,
    profile_id: UUID,
) -> str:
    """Mint a single-use `state` nonce and return the Google consent URL.

    `state` used to be `str(business_id)` — unsigned, guessable, and carrying
    no binding to the session that started the flow. It is now an opaque nonce
    whose row holds the business and the profile that will be recorded on the
    connection, so the callback never has to trust a value from the request.
    """
    # Before the nonce is minted: a consent URL that Google will refuse is not
    # worth a row, and the person should be told what is missing instead.
    client_id, _ = await _google_client(session, settings)
    callback = await redirect_uri(session, settings)
    nonce = secrets.token_urlsafe(32)

    await session.execute(
        text(
            """
            DELETE FROM amoeba.oauth_states
            WHERE created_at < now() - make_interval(hours => :prune_hours)
            """
        ),
        {"prune_hours": _OAUTH_STATE_PRUNE_HOURS},
    )
    await session.execute(
        text(
            """
            INSERT INTO amoeba.oauth_states (business_id, profile_id, nonce)
            VALUES (:business_id, :profile_id, :nonce)
            """
        ),
        {"business_id": business_id, "profile_id": profile_id, "nonce": nonce},
    )

    params = {
        "client_id": client_id,
        "redirect_uri": callback,
        "response_type": "code",
        "scope": _SCOPES,
        "access_type": "offline",
        "prompt": "consent",
        "state": nonce,
    }
    return f"{_OAUTH_AUTHORIZE_URL}?{urlencode(params)}"


def _invalid_state() -> ApplicationError:
    return ApplicationError(
        status_code=400,
        problem_type="invalid-oauth-state",
        title="Invalid OAuth state",
        detail="The connect link is unknown, already used, or expired. Start the connection again.",
    )


async def consume_oauth_state(session: AsyncSession, *, state: str) -> tuple[UUID, UUID]:
    """Redeem a `state` nonce exactly once and return `(business_id, profile_id)`.

    Consumption is the same statement as the lookup: the `consumed_at IS NULL`
    predicate plus the row lock `UPDATE` takes means two concurrent callbacks
    carrying the same nonce cannot both succeed.
    """
    candidate = (state or "").strip()
    if not candidate or len(candidate) > MAX_STATE_LENGTH:
        raise _invalid_state()

    row = (
        await session.execute(
            text(
                """
                UPDATE amoeba.oauth_states
                SET consumed_at = now()
                WHERE nonce = :nonce
                  AND consumed_at IS NULL
                  AND created_at > now() - make_interval(mins => :ttl_minutes)
                RETURNING business_id, profile_id
                """
            ),
            {"nonce": candidate, "ttl_minutes": OAUTH_STATE_TTL_MINUTES},
        )
    ).mappings().one_or_none()

    if row is None:
        raise _invalid_state()
    return row["business_id"], row["profile_id"]


def _token_is_expiring(expires_at: datetime) -> bool:
    return expires_at <= datetime.now(UTC) + timedelta(minutes=5)


async def exchange_code(
    session: AsyncSession,
    settings: Settings,
    *,
    code: str,
    business_id: UUID,
    connected_by_profile_id: UUID | None,
) -> None:
    client_id, client_secret = await _google_client(session, settings)
    callback = await redirect_uri(session, settings)
    async with httpx.AsyncClient() as client:
        resp = await client.post(_TOKEN_URL, data={
            "code": code,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": callback,
            "grant_type": "authorization_code",
        })
        if resp.status_code != 200:
            raise ApplicationError(
                status_code=502,
                problem_type="gmail-oauth-failed",
                title="Gmail OAuth failed",
                detail=f"Token exchange returned {resp.status_code}.",
            )
        token_data = resp.json()

    access_token = token_data["access_token"]
    refresh_token = (token_data.get("refresh_token") or "").strip()
    expires_in = token_data.get("expires_in", 3600)
    token_expires_at = datetime.now(UTC) + timedelta(seconds=expires_in)

    # Google omits `refresh_token` on re-consent. The upsert below preserves the
    # stored one in that case, but a *new* connection with no refresh token can
    # never refresh and would fail silently a hour later, so refuse it here
    # while the user is still in the flow and can be told what to do.
    existing_refresh_token = (
        await session.execute(
            text(
                f"""
                SELECT {token_secrets.decrypt_token_sql("refresh_token_encrypted")}
                FROM amoeba.gmail_connections
                WHERE business_id = :business_id
                """
            ),
            {"business_id": business_id, **token_secrets.token_key_params(settings)},
        )
    ).scalar_one_or_none()
    if not refresh_token and not (existing_refresh_token or "").strip():
        raise ApplicationError(
            status_code=502,
            problem_type="gmail-refresh-token-missing",
            title="Gmail authorization incomplete",
            detail=(
                "Google did not return a refresh token for this new connection. "
                "Remove Amoeba from your Google account's third-party access list "
                "and connect again."
            ),
        )

    # Fetch Gmail address for this token
    async with httpx.AsyncClient() as client:
        profile_resp = await client.get(
            _GMAIL_PROFILE_URL,
            headers={"Authorization": f"Bearer {access_token}"},
        )
        profile_resp.raise_for_status()
        gmail_address = profile_resp.json()["emailAddress"]

    # Register Pub/Sub watch. A failure here is not fatal — it leaves
    # `pubsub_watch_expiry` NULL, which `renew_expiring_watches` now treats as
    # "needs registering" rather than skipping forever.
    #
    # With no topic configured there is nothing to register against, and asking
    # Google anyway earns a 400 that reads in the log exactly like a broken
    # grant. Skipping it keeps the one real cause — the deployment has no
    # Pub/Sub topic — legible, and `push_configured` is what the UI reports so
    # the missing watch is not mistaken for a healthy one.
    watch_expiry: datetime | None = None
    topic = await push_topic(session, settings)
    if not topic:
        logger.info(
            "Gmail connected without a Pub/Sub watch: no topic is configured, "
            "so inbox sync is polling-only until one is entered under "
            "Settings → Setup, at which point watch renewal arms this mailbox",
            extra={"business_id": str(business_id)},
        )
    else:
        try:
            watch_expiry = await _register_watch(access_token, topic)
        except Exception:
            logger.warning(
                "Gmail Pub/Sub watch registration failed; renewal will retry",
                extra={"business_id": str(business_id)},
                exc_info=True,
            )

    await session.execute(text(f"""
        INSERT INTO amoeba.gmail_connections
            (business_id, connected_by_profile_id, gmail_address,
             refresh_token_encrypted, access_token_encrypted, token_expires_at,
             pubsub_watch_expiry, status, updated_at)
        VALUES
            (:business_id, :profile_id, :gmail_address,
             {token_secrets.encrypt_token_sql("refresh_token")},
             {token_secrets.encrypt_token_sql("access_token")}, :token_expires_at,
             :watch_expiry, 'active', now())
        ON CONFLICT (business_id) DO UPDATE SET
            connected_by_profile_id = COALESCE(
                EXCLUDED.connected_by_profile_id,
                amoeba.gmail_connections.connected_by_profile_id
            ),
            gmail_address           = EXCLUDED.gmail_address,
            -- Google omits refresh_token on re-consent; writing EXCLUDED
            -- unconditionally overwrote a working token with ''.
            refresh_token_encrypted = CASE
                WHEN :refresh_token <> '' THEN EXCLUDED.refresh_token_encrypted
                ELSE amoeba.gmail_connections.refresh_token_encrypted
            END,
            access_token_encrypted  = EXCLUDED.access_token_encrypted,
            token_expires_at        = EXCLUDED.token_expires_at,
            pubsub_watch_expiry     = EXCLUDED.pubsub_watch_expiry,
            status                  = 'active',
            needs_reauth_at         = NULL,
            updated_at              = now()
    """), {
        "business_id": business_id,
        "profile_id": connected_by_profile_id,
        "gmail_address": gmail_address,
        "refresh_token": refresh_token,
        "access_token": access_token,
        "token_expires_at": token_expires_at,
        "watch_expiry": watch_expiry,
        **token_secrets.token_key_params(settings),
    })


def _is_definitive_auth_failure(status_code: int, body: dict) -> bool:
    """True only when Google says *this user's grant* is dead.

    The question is never how severe the response looks. It is whose credential
    Google is complaining about, because only the user can fix theirs and only
    ops can fix ours.

    * ``400 invalid_grant`` is about the user's grant: revoked from their
      Google account, superseded, or expired from disuse. Nothing but
      re-consent brings it back, so it is the one definitive failure.

    * ``401``, ``400 invalid_client`` and ``400 unauthorized_client`` are about
      *our* client credentials, and a wrong or freshly rotated
      ``AMOEBA_GOOGLE_CLIENT_SECRET`` produces them for every connection at
      once — as a bare 401, which is how Google returns ``invalid_client``.
      Calling those definitive would flip every healthy mailbox to
      ``needs_reauth``, tell every user their connection expired, fail the
      Reconnect too (``exchange_code`` posts the same bad secret to this same
      endpoint), and still leave every row needing a manual reconnect after ops
      restores the secret — though no grant was ever revoked. They are an ops
      incident, so they are transient and the connection is left alone to
      recover by itself.

    * ``400 invalid_request`` is about the request rather than the grant, and a
      malformed ``google_client_id`` earns it for every connection at once,
      exactly like a rotated secret. Its two other causes are both decided
      before any request is made, where the fact is certain instead of inferred
      from an ambiguous error code: a client id that is missing altogether stops
      at `_google_client`, and a refresh token we no longer hold stops in
      `get_valid_access_token`.

    * A 5xx, a timeout or a rate limit is Google having a bad minute.
    """
    return status_code == 400 and body.get("error") == "invalid_grant"


#: `AND status <> 'disconnected'` is not redundant with the SELECT that
#: precedes every use of this. Nothing holds a lock between the two, so a
#: disconnect that commits while a refresh is in flight would otherwise be
#: overwritten here -- and the status endpoint, which is what usually drives
#: that refresh, would then commit it. The user clicks Disconnect and the tab
#: tells them to reconnect a connection they just removed.
_NEEDS_REAUTH_SQL = text("""
    UPDATE amoeba.gmail_connections
    SET status = 'needs_reauth',
        needs_reauth_at = now(),
        updated_at = now()
    WHERE id = :id AND status <> 'disconnected'
""")


def _needs_reauth_error() -> ApplicationError:
    """One problem type for every route that "the user must reconnect" reaches."""
    return ApplicationError(
        status_code=502,
        problem_type="gmail-token-refresh-failed",
        title="Gmail token refresh failed",
        detail="The Gmail connection needs to be re-authorized.",
    )


async def get_valid_access_token(
    session: AsyncSession,
    settings: Settings,
    *,
    connection_id: UUID,
) -> str:
    row = (await session.execute(text(f"""
        SELECT {token_secrets.decrypt_token_sql("access_token_encrypted")} AS access_token,
               token_expires_at,
               {token_secrets.decrypt_token_sql("refresh_token_encrypted")} AS refresh_token
        FROM amoeba.gmail_connections
        WHERE id = :id AND is_active = true
    """), {"id": connection_id, **token_secrets.token_key_params(settings)})).mappings().one_or_none()

    if row is None:
        raise ApplicationError(
            status_code=404,
            problem_type="gmail-not-connected",
            title="Gmail not connected",
            detail="No active Gmail connection found.",
        )

    if row["token_expires_at"] and not _token_is_expiring(row["token_expires_at"]):
        return row["access_token"]

    refresh_token = (row["refresh_token"] or "").strip()
    if not refresh_token:
        # An active row with nothing to refresh with. Posting it anyway earns a
        # 400 `invalid_request` that is indistinguishable from the one a
        # malformed `google_client_id` produces, so the call would have to be
        # classified transient and this connection would read `active` forever
        # while every scan told the user to try again shortly. Decided here
        # instead, where the fact is certain rather than inferred: no refresh
        # token means only reconnecting can fix it.
        logger.warning(
            "Gmail connection has no refresh token; marking it needs_reauth",
            extra={"connection_id": str(connection_id)},
        )
        await session.execute(_NEEDS_REAUTH_SQL, {"id": connection_id})
        raise _needs_reauth_error()

    # Refresh. The client credentials are resolved first and their absence is
    # fatal here too: posting an empty `client_id` earns a 400 `invalid_request`
    # that `_is_definitive_auth_failure` has to treat as transient, so every
    # scan would report "try again shortly" forever over a setting nobody had
    # entered.
    client_id, client_secret = await _google_client(session, settings)
    async with httpx.AsyncClient(timeout=_TOKEN_REFRESH_TIMEOUT_SECONDS) as client:
        resp = await client.post(_TOKEN_URL, data={
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        })
        if resp.status_code != 200:
            try:
                error_body = resp.json()
            except ValueError:
                error_body = {}

            if _is_definitive_auth_failure(resp.status_code, error_body):
                await session.execute(_NEEDS_REAUTH_SQL, {"id": connection_id})
                raise _needs_reauth_error()

            # `oauth_error` is what distinguishes ops's problem from Google's:
            # a broken client secret arrives here as `invalid_client` (usually
            # under a bare 401) on every connection at once, and the status code
            # alone would not say so.
            logger.warning(
                "Gmail token refresh failed transiently; leaving the connection active",
                extra={
                    "connection_id": str(connection_id),
                    "status_code": resp.status_code,
                    "oauth_error": error_body.get("error"),
                },
            )
            raise ApplicationError(
                status_code=502,
                problem_type="gmail-token-refresh-unavailable",
                title="Gmail is temporarily unavailable",
                detail="Could not refresh the Gmail token. This is usually temporary; try again shortly.",
            )
        token_data = resp.json()

    new_token = token_data["access_token"]
    expires_in = token_data.get("expires_in", 3600)
    new_expiry = datetime.now(UTC) + timedelta(seconds=expires_in)

    await session.execute(text(f"""
        UPDATE amoeba.gmail_connections
        SET access_token_encrypted = {token_secrets.encrypt_token_sql("token")},
            token_expires_at = :expiry, updated_at = now()
        WHERE id = :id
    """), {
        "token": new_token, "expiry": new_expiry, "id": connection_id,
        **token_secrets.token_key_params(settings),
    })

    return new_token


async def get_connection_by_business(session: AsyncSession, *, business_id: UUID) -> dict | None:
    """The live connection only. Callers that must report a dead one want
    `get_connection_state` instead; this deliberately hides `needs_reauth`."""
    row = (await session.execute(text("""
        SELECT id, business_id, gmail_address, is_active,
               pubsub_watch_expiry, token_expires_at, inbox_synced_through, created_at
        FROM amoeba.gmail_connections
        WHERE business_id = :business_id AND is_active = true
    """), {"business_id": business_id})).mappings().one_or_none()
    return dict(row) if row else None


async def get_connection_state(session: AsyncSession, *, business_id: UUID) -> dict | None:
    """Return the connection whatever its state, for the status endpoint.

    Unlike `get_connection_by_business` this includes `needs_reauth` rows,
    because telling the user their connection expired is the entire point.
    Deliberately disconnected rows are excluded — those are indistinguishable
    from never having connected, which is what the user asked for.
    """
    row = (await session.execute(text("""
        SELECT id, business_id, gmail_address, is_active, status, needs_reauth_at,
               pubsub_watch_expiry, token_expires_at, inbox_synced_through, created_at
        FROM amoeba.gmail_connections
        WHERE business_id = :business_id AND status <> 'disconnected'
    """), {"business_id": business_id})).mappings().one_or_none()
    return dict(row) if row else None


async def get_connection_by_email(session: AsyncSession, *, gmail_address: str) -> dict | None:
    row = (await session.execute(text("""
        SELECT id, business_id, gmail_address, is_active, last_history_id,
               pubsub_watch_expiry, token_expires_at, created_at
        FROM amoeba.gmail_connections
        WHERE gmail_address = :email AND is_active = true
    """), {"email": gmail_address})).mappings().one_or_none()
    return dict(row) if row else None


async def disconnect(session: AsyncSession, settings: Settings, *, business_id: UUID) -> None:
    """Stop the watch, revoke the grant at Google, and clear both tokens.

    Marking the row inactive was not a disconnect: the refresh token stayed
    available in the database and the grant stayed live in the user's Google
    account, so anything that read the row directly could still act as them.

    The guard is `status <> 'disconnected'`, not `is_active = true`: an expired
    connection is `needs_reauth`, so `is_active` is false and this would return
    without revoking anything. Those are precisely the rows whose grant is
    still live and whose refresh token is still in the table, and the UI offers
    no other way to revoke them.
    """
    row = (await session.execute(text(f"""
        SELECT id,
               {token_secrets.decrypt_token_sql("access_token_encrypted")} AS access_token,
               token_expires_at,
               {token_secrets.decrypt_token_sql("refresh_token_encrypted")} AS refresh_token
        FROM amoeba.gmail_connections
        WHERE business_id = :business_id AND status <> 'disconnected'
    """), {"business_id": business_id, **token_secrets.token_key_params(settings)})).mappings().one_or_none()

    if row is None:
        return

    connection_id = row["id"]
    refresh_token = (row["refresh_token"] or "").strip()

    # Best-effort: stop the Pub/Sub watch
    try:
        token = await get_valid_access_token(session, settings, connection_id=connection_id)
        async with httpx.AsyncClient() as client:
            await client.post(
                _GMAIL_WATCH_STOP_URL,
                headers={"Authorization": f"Bearer {token}"},
            )
    except Exception:
        logger.warning(
            "Could not stop the Gmail Pub/Sub watch during disconnect",
            extra={"connection_id": str(connection_id)},
            exc_info=True,
        )

    if refresh_token:
        try:
            async with httpx.AsyncClient() as client:
                revoke_resp = await client.post(_REVOKE_URL, data={"token": refresh_token})
            if revoke_resp.status_code != 200:
                logger.warning(
                    "Google refused the Gmail token revocation (status %s); "
                    "the grant may still be live in the user's account",
                    revoke_resp.status_code,
                    extra={"connection_id": str(connection_id)},
                )
        except Exception:
            logger.warning(
                "Gmail token revocation request failed; the grant may still be live",
                extra={"connection_id": str(connection_id)},
                exc_info=True,
            )

    await session.execute(text("""
        UPDATE amoeba.gmail_connections
        SET status = 'disconnected',
            needs_reauth_at = NULL,
            refresh_token_encrypted = NULL,
            access_token_encrypted = NULL,
            token_expires_at = NULL,
            pubsub_watch_expiry = NULL,
            updated_at = now()
        WHERE business_id = :business_id
    """), {"business_id": business_id})


async def push_topic(session: AsyncSession, settings: Settings) -> str:
    """The Pub/Sub topic Gmail should publish this mailbox's arrivals to, or `""`.

    Read through `deployment_settings` for the same reason the OAuth client is:
    `AMOEBA_GOOGLE_PUBSUB_TOPIC` was never set on this deployment, so push was
    never switched on — and a deployment that has to be redeployed to turn its
    automation on is one where the automation stays off. The environment still
    wins where it is set.
    """
    return await deployment_settings.effective(
        session, "google_pubsub_topic", settings=settings
    )


async def push_configured(session: AsyncSession, settings: Settings) -> bool:
    """Whether this deployment has a Pub/Sub topic for Gmail to push to.

    Without one there is no push half of Gmail sync at all — no watch can be
    registered, so nothing tells Amoeba that mail has arrived and polling is
    the only path. Reported to the UI, because a connection with no watch is
    otherwise indistinguishable from a healthy one, and that is how an inbox
    goes forty days unread behind a green tick.
    """
    return bool(await push_topic(session, settings))


async def renew_expiring_watches(
    session: AsyncSession, settings: Settings
) -> tuple[int, list[str]]:
    """Re-register Gmail watches that are near expiry, lapsed, or never made.

    A Gmail watch lasts seven days, so this is what keeps push alive; the
    predicate covers three states at once, which is deliberate:

    * `pubsub_watch_expiry IS NULL` — never registered, because `_register_watch`
      failed at connect time or no topic was configured then. The previous
      `expiry <= now() + 24h` predicate is never true for NULL, so those
      connections were never retried and push silently never worked for them.
      This is now the ordinary way a watch comes to exist at all: the topic is
      a deployment setting, so it is usually entered *after* the mailbox was
      connected, and nothing but this job arms the connections that were made
      before it. Without that, switching push on would mean reconnecting every
      mailbox by hand.
    * already in the past — the watch lapsed, which is the state a mailbox is
      left in by any gap in this job running. Re-registering is the only way
      back; nothing else re-arms a lapsed watch.
    * within 24 hours — the ordinary renewal case.
    """
    topic = await push_topic(session, settings)
    if not topic:
        # Not an error, and not something to retry per connection: there is no
        # topic to watch against. Said once, here, rather than as one failed
        # Google call per mailbox per run.
        logger.warning(
            "Gmail watch renewal skipped: no Pub/Sub topic is configured, so "
            "inbox sync depends entirely on polling (POST /v1/connectors/gmail/scan-all)"
        )
        return 0, []

    rows = (await session.execute(text("""
        SELECT id FROM amoeba.gmail_connections
        WHERE is_active = true
          AND (
              pubsub_watch_expiry IS NULL
              OR pubsub_watch_expiry <= now() + interval '24 hours'
          )
    """))).scalars().all()

    renewed = 0
    errors: list[str] = []
    for connection_id in rows:
        try:
            token = await get_valid_access_token(session, settings, connection_id=connection_id)
            watch_expiry = await _register_watch(token, topic)
            await session.execute(text("""
                UPDATE amoeba.gmail_connections
                SET pubsub_watch_expiry = :expiry, updated_at = now()
                WHERE id = :id
            """), {"expiry": watch_expiry, "id": connection_id})
            renewed += 1
        except Exception as exc:
            logger.warning(
                "Gmail watch renewal failed",
                extra={"connection_id": str(connection_id)},
                exc_info=True,
            )
            errors.append(f"{connection_id}: {type(exc).__name__}")

    return renewed, errors


async def _register_watch(access_token: str, topic: str) -> datetime:
    """Ask Gmail to publish this mailbox's arrivals to `topic`.

    Takes the topic rather than `Settings` because it is a deployment setting
    now: the caller has already resolved it, and resolving it twice could ask
    Google to watch a topic the caller has already decided not to use.
    """
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            _GMAIL_WATCH_URL,
            headers={"Authorization": f"Bearer {access_token}"},
            json={
                "topicName": topic,
                "labelIds": ["INBOX"],
            },
        )
        resp.raise_for_status()
        expiration_ms = int(resp.json()["expiration"])

    return datetime.fromtimestamp(expiration_ms / 1000, tz=UTC)
