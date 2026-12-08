"""Deployment-wide configuration, entered in the app when the environment has none.

Production had never been given `AMOEBA_GOOGLE_CLIENT_ID`,
`AMOEBA_GOOGLE_CLIENT_SECRET`, `AMOEBA_FRONTEND_URL` or an Anthropic key, so
"Connect Gmail" sent an empty `client_id` to Google and Google answered "Access
blocked: Authorization Error — Missing required parameter: client_id". Nothing
in Amoeba said what was wrong, and nothing offered a way to fix it. Every
self-hoster meets the same wall.

Three rules shape this module (docs/features/setup-configuration.md):

1. **An environment variable always wins.** A deployment configured the old way
   keeps working, never has a value in its database, and cannot be reconfigured
   out from under it by someone with a browser.
2. **A stored value never comes back out.** It is encrypted with the same
   pgcrypto path Gmail's tokens and Stripe's keys take, and `status` reports
   `configured` plus — for the settings that are not secret — a hint, masked
   except where the whole value is what the screen has to state.
   No function here returns a stored secret, and none of them log one.
3. **A missing value is named.** `not_configured` builds the error that says
   which setting is absent and where to put it, so no empty credential ever
   reaches Google or Anthropic again.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.auth.claims import Principal
from amoeba_api.core.config import Settings, get_settings
from amoeba_api.core.errors import ApplicationError
from amoeba_api.services import secrets as token_secrets
from amoeba_api.services.audit import append_audit_event


@dataclass(frozen=True)
class Setting:
    """One thing a deployment has to be told, and what it costs to omit it."""

    key: str
    #: The environment variable that takes precedence over any stored value.
    env_var: str
    label: str
    description: str
    #: What stops working while this is unset, in the words the screen shows.
    required_for: str
    #: A secret never has a hint, however it is stored.
    secret: bool
    #: False for the two settings that can only come from the environment.
    editable: bool
    #: The value in force when neither the environment nor the table has one.
    #: Only `frontend_url` and `in_app_scheduler` have one — the first because
    #: `Settings` has always defaulted it (removing that would break local
    #: development, which reaches the callback on localhost without configuring
    #: anything), the second because "off" is a real answer rather than a
    #: missing one.
    fallback: str = ""
    #: `"text"`, or `"boolean"` for a switch. A boolean setting stores only
    #: `"on"` or `"off"`, is never reported as a missing credential — off is an
    #: answer — and the screen renders it as a switch rather than as a field to
    #: paste a value into.
    kind: str = "text"


#: Every setting the Setup screen shows, in the order it shows them. The two
#: env-only entries are here so the screen can explain them; nothing ever writes
#: them, and `0055`'s check constraint refuses them at the database as well.
SETTINGS: tuple[Setting, ...] = (
    Setting(
        key="google_client_id",
        env_var="AMOEBA_GOOGLE_CLIENT_ID",
        label="Google OAuth client ID",
        description=(
            "From a Google Cloud OAuth 2.0 client of type Web application. The "
            "client's authorised redirect URI must be the callback URL below."
        ),
        required_for="Connecting a Gmail account, and refreshing its access afterwards",
        secret=False,
        editable=True,
    ),
    Setting(
        key="google_client_secret",
        env_var="AMOEBA_GOOGLE_CLIENT_SECRET",
        label="Google OAuth client secret",
        description="The secret issued alongside the OAuth client ID above.",
        required_for="Connecting a Gmail account, and refreshing its access afterwards",
        secret=True,
        editable=True,
    ),
    Setting(
        key="anthropic_api_key",
        env_var="AMOEBA_ANTHROPIC_API_KEY",
        label="Anthropic API key",
        description=(
            "From console.anthropic.com. Also read from ANTHROPIC_API_KEY when "
            "that is what the environment sets."
        ),
        required_for=(
            "Every agent: classifying email, reading statement PDFs, Ask Amoeba, "
            "and the accounting and collections agents"
        ),
        secret=True,
        editable=True,
    ),
    Setting(
        key="frontend_url",
        env_var="AMOEBA_FRONTEND_URL",
        label="Public app URL",
        description=(
            "Where this Amoeba is reached in a browser, with no path — the Gmail "
            "callback URL is derived from it."
        ),
        required_for="The Gmail OAuth callback, which Google must be told to return to",
        secret=False,
        editable=True,
        fallback="http://localhost:3000",
    ),
    Setting(
        key="token_encryption_key",
        env_var="AMOEBA_TOKEN_ENCRYPTION_KEY",
        label="Token encryption key",
        description=(
            "Encrypts Gmail tokens, Stripe keys and everything on this screen, so "
            "it cannot live in the database it protects. Environment only."
        ),
        required_for="Storing any credential at all, including the ones above",
        secret=True,
        editable=False,
    ),
    Setting(
        key="in_app_scheduler",
        env_var="AMOEBA_IN_APP_SCHEDULER",
        label="Run the schedule inside the app",
        description=(
            "Off by default: this deployment's scheduled jobs are expected to be "
            "called from outside, by Cloud Scheduler. Turn it on and Amoeba runs "
            "them itself, on a loop in the API process — which is what a local "
            "install or a self-hoster without Cloud Scheduler needs, and what was "
            "missing when the inbox stopped pulling bills for forty days. Takes "
            "effect when the API next starts; turning it off stops the loop "
            "within a minute."
        ),
        required_for=(
            "Running the Gmail sweep, the payment reminders, the watch renewals "
            "and the agent task queue when nothing outside this deployment calls "
            "them"
        ),
        secret=False,
        editable=True,
        fallback="off",
        kind="boolean",
    ),
    Setting(
        key="google_pubsub_topic",
        env_var="AMOEBA_GOOGLE_PUBSUB_TOPIC",
        label="Gmail push topic",
        description=(
            "The Pub/Sub topic Gmail publishes new-mail notifications to, as "
            "projects/<project>/topics/<topic>. Gmail's own service account has "
            "to be allowed to publish to it, and a push subscription on it has "
            "to point at /v1/connectors/gmail/webhook."
        ),
        required_for=(
            "Reviewing mail as it arrives. Until this is set no watch can be "
            "registered, and mail is only read when somebody scans"
        ),
        secret=False,
        editable=True,
    ),
    Setting(
        key="google_pubsub_audience",
        env_var="AMOEBA_GOOGLE_PUBSUB_AUDIENCE",
        label="Gmail push audience",
        description=(
            "The audience on that push subscription's OIDC token, normally the "
            "webhook's own URL. Set it and the webhook verifies Google's signed "
            "token; leave it unset and the webhook falls back to the scheduler "
            "token below."
        ),
        required_for=(
            "Proving a push came from Google rather than from anyone who found "
            "the webhook URL"
        ),
        secret=False,
        editable=True,
    ),
    Setting(
        key="google_scheduler_token",
        env_var="AMOEBA_GOOGLE_SCHEDULER_TOKEN",
        label="Scheduler token",
        description=(
            "Authenticates Cloud Scheduler and Pub/Sub into Amoeba, and that check "
            "runs before any database read. Environment only."
        ),
        required_for="The scheduled Gmail scans, reminder sends and watch renewals",
        secret=True,
        editable=False,
    ),
)

_BY_KEY: dict[str, Setting] = {setting.key: setting for setting in SETTINGS}

#: Long enough for any key or URL anyone actually has, short enough that the
#: column is not a place to paste a file.
MAX_VALUE_LENGTH = 4096

#: How many characters of a non-secret value the hint may show.
_HINT_TAIL = 6

#: Non-secret settings whose hint is the whole value, because the screen is
#: useless without it: the public app URL is what the callback to register is
#: built from, and the two Pub/Sub values are what an operator has to compare
#: against the topic and the subscription they created in Google. A tail of six
#: characters of `projects/amoeba/topics/gmail` identifies nothing.
_SHOWN_IN_FULL = frozenset({"frontend_url", "google_pubsub_topic", "google_pubsub_audience"})

#: Long enough that a hot path — every classified email, every agent run —
#: queries once per half minute rather than once per call; short enough that a
#: value entered on the Setup screen takes effect while the person is still
#: looking at it.
CACHE_TTL_SECONDS = 30.0

#: key -> (value, monotonic expiry). Mutated only under `_cache_lock`, which is
#: never held across an `await`, so two coroutines that miss at the same moment
#: both read the database and both write the same value — wasteful once, never
#: wrong. What the lock rules out is a torn read of the dict itself, including
#: from the threadpool a sync dependency might run on.
#:
#: The cache is per process. Amoeba runs several worker processes, so a value
#: written in one may take up to `CACHE_TTL_SECONDS` to be seen by another;
#: `invalidate` only clears the cache of the process that handled the write.
#: That is the deliberate trade for not querying on every model call — nothing
#: here is a permission decision, and thirty seconds of an old API key resolves
#: itself.
_cache: dict[str, tuple[str, float]] = {}
_cache_lock = threading.Lock()


def setting(key: str) -> Setting:
    """The setting `key` names, or a 404 for a key nothing knows about."""
    found = _BY_KEY.get(key)
    if found is None:
        raise ApplicationError(
            status_code=404,
            problem_type="deployment-setting-unknown",
            title="Unknown setting",
            detail="There is no deployment setting by that name.",
        )
    return found


def invalidate(key: str | None = None) -> None:
    """Forget the cached value of `key`, or of everything."""
    with _cache_lock:
        if key is None:
            _cache.clear()
        else:
            _cache.pop(key, None)


def not_configured(
    key: str,
    *,
    problem_type: str,
    title: str,
    also: str = "",
) -> ApplicationError:
    """A 503 that names the missing setting and where to add it.

    The incident this feature exists for was an empty `client_id` reaching
    Google, whose error mentioned Amoeba not at all. Every fatal read site
    raises through here instead, so the answer arrives with the question.
    """
    target = setting(key)
    detail = (
        f"{target.label} is not configured, so this cannot run. "
        f"Add it under Settings → Setup, or set {target.env_var} in the environment."
    )
    return ApplicationError(
        status_code=503,
        problem_type=problem_type,
        title=title,
        detail=f"{detail} {also}".strip(),
    )


def _env_value(settings: Settings, target: Setting) -> str:
    """What the environment says, or `""`.

    `model_fields_set` is the test for "somebody set this", not truthiness:
    `frontend_url` defaults to `http://localhost:3000`, and a default is not a
    configuration decision. Without this check that default would win forever
    and a stored value could never be reached.

    `None` is the same statement made by a tri-state field — `in_app_scheduler`
    is `bool | None`, and `None` is "nobody said" rather than "off", so it must
    not be stringified into an environment value that wins.
    """
    if target.key not in settings.model_fields_set:
        return ""
    raw = getattr(settings, target.key, "")
    if raw is None:
        return ""
    value = raw.get_secret_value() if hasattr(raw, "get_secret_value") else str(raw)
    return value.strip()


def _can_reach_the_table(settings: Settings) -> bool:
    """Whether a stored value could be decrypted at all.

    With no `AMOEBA_TOKEN_ENCRYPTION_KEY` there is nothing readable in the
    table, and `token_key_params` would raise. A Gmail scan is not the place to
    discover that, so reads treat it as "no stored value" and the fatal error
    the caller raises names the setting it actually wanted.
    """
    return bool(settings.token_encryption_key.get_secret_value().strip())


async def _stored(
    session: AsyncSession,
    target: Setting,
    settings: Settings,
    *,
    use_cache: bool = True,
) -> str:
    """The decrypted row, cached for `CACHE_TTL_SECONDS`, or `""`.

    A write path passes `use_cache=False`. It reads inside its own uncommitted
    transaction, and caching what it sees there would publish a value that a
    rollback then takes away — for up to the whole TTL, to every request the
    process handles. Writes invalidate instead, which a rollback cannot spoil.
    """
    now = time.monotonic()
    if use_cache:
        with _cache_lock:
            cached = _cache.get(target.key)
        if cached is not None and cached[1] > now:
            return cached[0]

    value = ""
    if _can_reach_the_table(settings):
        row = (
            await session.execute(
                text(
                    f"""
                    SELECT {token_secrets.decrypt_token_sql("value_encrypted")} AS value
                    FROM amoeba.deployment_settings
                    WHERE key = :key
                    """
                ),
                {"key": target.key, **token_secrets.token_key_params(settings)},
            )
        ).scalar_one_or_none()
        value = (row or "").strip()

    if use_cache:
        with _cache_lock:
            _cache[target.key] = (value, time.monotonic() + CACHE_TTL_SECONDS)
    return value


async def effective(
    session: AsyncSession, key: str, *, settings: Settings | None = None
) -> str:
    """The value in force: the environment, else the stored row, else `""`.

    Never raises for a missing value — a caller that cannot proceed without one
    decides that itself, through `not_configured`, because only it knows what
    stops working.
    """
    target = setting(key)
    settings = settings if settings is not None else get_settings()

    env_value = _env_value(settings, target)
    if env_value:
        return env_value
    if not target.editable:
        # Nothing ever wrote these, and `0055` refuses them, so there is no row
        # to look for.
        return ""
    return await _stored(session, target, settings) or target.fallback


#: What counts as on and off in a stored or environment value. Wider than
#: anything the UI sends, because the same answer arrives from
#: `AMOEBA_IN_APP_SCHEDULER=true` and from a person typing `1`, and a
#: deployment switch that silently reads an unrecognised spelling as off is how
#: somebody thinks they enabled the scheduler and did not.
_TRUTHY = frozenset({"1", "true", "t", "yes", "y", "on"})
_FALSY = frozenset({"0", "false", "f", "no", "n", "off"})


#: The switch that decides whether this deployment runs its own schedule. Named
#: here so `services/in_app_scheduler.py` and the Automations read model agree
#: about which row they are asking about.
IN_APP_SCHEDULER = "in_app_scheduler"


async def effective_bool(
    session: AsyncSession, key: str, *, settings: Settings | None = None
) -> bool:
    """`effective`, read as a switch. Anything unrecognised is off.

    Off rather than on for an unreadable value, and deliberately: the one thing
    this flag turns on sends email to real customers, so a value nobody can
    parse must not be taken as permission to start sending.
    """
    raw = (await effective(session, key, settings=settings)).strip().casefold()
    return raw in _TRUTHY


def _hint(target: Setting, value: str) -> str | None:
    """What may be shown about a value. Never a secret, never the whole of one.

    The public app URL and the two Pub/Sub values are shown in full: none of
    them is a credential, and each is something the screen has to be able to
    state — the callback URL built from the first, and the topic and audience
    that have to match what was created in Google. The client ID comes back as
    its last few characters only — it is not a secret either (it travels in
    every consent URL), but the one rule this table has no exception to is that
    a stored value is not returned.
    """
    if target.secret or not value:
        return None
    if target.key in _SHOWN_IN_FULL or target.kind == "boolean":
        return value
    return value if len(value) <= _HINT_TAIL else f"…{value[-_HINT_TAIL:]}"


async def _entry(
    session: AsyncSession,
    target: Setting,
    settings: Settings,
    *,
    use_cache: bool = True,
) -> dict[str, Any]:
    env_value = _env_value(settings, target)
    stored = (
        await _stored(session, target, settings, use_cache=use_cache)
        if not env_value and target.editable
        else ""
    )
    value = env_value or stored
    if env_value:
        source = "environment"
    elif stored:
        source = "database"
    else:
        source = "unset"
    return {
        "key": target.key,
        "label": target.label,
        "description": target.description,
        "source": source,
        "configured": bool(value),
        # For `frontend_url` the hint is the URL actually in force, including the
        # built-in fallback: `source` says whether anyone chose it, and the
        # screen still needs the real value to show the callback to register.
        "hint": _hint(target, value or target.fallback),
        "required_for": target.required_for,
        "editable": target.editable,
        "env_var": target.env_var,
        # Stated rather than inferred: the screen decides whether to render a
        # hint from this, and a row it cannot classify must be treated as secret.
        "secret": target.secret,
        "kind": target.kind,
    }


async def status(
    session: AsyncSession, *, settings: Settings | None = None
) -> list[dict[str, Any]]:
    """Every setting and where its value comes from. Never a value."""
    settings = settings if settings is not None else get_settings()
    return [await _entry(session, target, settings) for target in SETTINGS]


def _editable(key: str) -> Setting:
    target = setting(key)
    if not target.editable:
        raise ApplicationError(
            status_code=422,
            problem_type="deployment-setting-not-editable",
            title="That setting cannot be stored",
            detail=(
                f"{target.label} can only come from the environment: "
                f"{target.description} Set {target.env_var} instead."
            ),
        )
    return target


def _rejected(detail: str) -> ApplicationError:
    """A 422 that explains the rule without ever quoting what was sent.

    Not even for the two non-secret settings: the value that failed validation
    is the one most likely to be a secret pasted into the wrong field, and a
    problem response is logged, displayed and forwarded.
    """
    return ApplicationError(
        status_code=422,
        problem_type="deployment-setting-invalid",
        title="That value cannot be used",
        detail=detail,
    )


def _validated(target: Setting, value: str) -> str:
    candidate = value.strip()
    if not candidate:
        raise _rejected(
            f"{target.label} cannot be blank. To stop storing it, delete it instead."
        )
    if len(candidate) > MAX_VALUE_LENGTH:
        raise _rejected(
            f"{target.label} is longer than {MAX_VALUE_LENGTH} characters, "
            "which no value of this kind is."
        )
    if target.kind == "boolean":
        # Normalised on the way in, so the column holds one of two strings and
        # every reader agrees about what it says.
        folded = candidate.casefold()
        if folded in _TRUTHY:
            return "on"
        if folded in _FALSY:
            return "off"
        raise _rejected(
            f"{target.label} is a switch: it can only be set to on or off."
        )
    if target.key != "frontend_url":
        return candidate

    parts = urlsplit(candidate)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise _rejected(
            "The public app URL must be an http:// or https:// URL with a hostname, "
            "for example https://amoeba.example.com."
        )
    if parts.path.strip("/") or parts.query or parts.fragment:
        raise _rejected(
            "The public app URL must have no path, query or fragment — just the "
            "scheme and host, because Amoeba appends the rest itself."
        )
    # Stored without a trailing slash so `<frontend_url>/api/gmail/callback` is
    # the same string however it was typed; Google matches redirect URIs exactly.
    return f"{parts.scheme}://{parts.netloc}"


async def put(
    session: AsyncSession,
    key: str,
    value: str,
    principal: Principal,
    *,
    business_id: UUID,
    request_id: str,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Store `value` encrypted, audit that it changed, and forget the cache.

    Never commits — the route owns the transaction, as every write here does.
    `business_id` is only where the audit event is appended: the setting itself
    is deployment-wide, and the trail is per business.
    """
    target = _editable(key)
    settings = settings if settings is not None else get_settings()
    if not _can_reach_the_table(settings):
        raise not_configured(
            "token_encryption_key",
            problem_type="deployment-settings-unavailable",
            title="Settings cannot be stored yet",
            also="Nothing was saved; a credential is never written unencrypted.",
        )
    stored = _validated(target, value)
    before = await _entry(session, target, settings, use_cache=False)

    await session.execute(
        text(
            f"""
            INSERT INTO amoeba.deployment_settings
                (key, value_encrypted, updated_by_user_id)
            VALUES (:key, {token_secrets.encrypt_token_sql("value")}, :user_id)
            ON CONFLICT (key) DO UPDATE SET
                value_encrypted    = EXCLUDED.value_encrypted,
                updated_by_user_id = EXCLUDED.updated_by_user_id,
                updated_at         = now(),
                version            = amoeba.deployment_settings.version + 1
            """
        ),
        {
            "key": target.key,
            "value": stored,
            "user_id": principal.profile_id,
            **token_secrets.token_key_params(settings),
        },
    )

    # The value is deliberately absent from both states. An audit trail records
    # that a credential changed and who changed it; holding a copy of every
    # secret ever entered, in a table built to be exported, would make the trail
    # the softest place to steal them from.
    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key="deployment_setting.updated",
        resource_type="deployment_setting",
        resource_id=business_id,
        before_state={"key": target.key, "source": before["source"]},
        after_state={"key": target.key, "source": "database"},
        request_id=request_id,
    )

    invalidate(target.key)
    return await _entry(session, target, settings, use_cache=False)


async def delete(
    session: AsyncSession,
    key: str,
    principal: Principal,
    *,
    business_id: UUID,
    request_id: str,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Remove the stored value, falling back to the environment or to unset."""
    target = _editable(key)
    settings = settings if settings is not None else get_settings()
    before = await _entry(session, target, settings, use_cache=False)

    await session.execute(
        text("DELETE FROM amoeba.deployment_settings WHERE key = :key"),
        {"key": target.key},
    )
    invalidate(target.key)
    after = await _entry(session, target, settings, use_cache=False)

    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key="deployment_setting.cleared",
        resource_type="deployment_setting",
        resource_id=business_id,
        before_state={"key": target.key, "source": before["source"]},
        after_state={"key": target.key, "source": after["source"]},
        request_id=request_id,
    )
    return after
