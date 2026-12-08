"""Connecting a Stripe account by API key.

A Stripe key is not like the other credentials here. Depending on which one is
pasted it can read every payment the business has ever taken, and a full secret
key can also move its money. So this module is built around three rules:

1. **The key is verified before it is stored.** A key that does not work is
   rejected at the moment someone can still fix it, rather than saved and
   discovered broken by a sync at 3am.
2. **The key is never readable through the API.** It is encrypted at rest with
   the same pgcrypto path Gmail's tokens use, and only the last four characters
   ever come back out. Nothing in this module returns the key itself.
3. **What the key can do is reported, not assumed.** Stripe's prefixes state
   whether a key is restricted or full and whether it is test or live, and the
   permissions of a restricted key are established by actually reading each
   endpoint. A restricted key missing `payouts` is worth saying at connect time;
   discovering it as an empty sync later tells nobody anything.

The choice between a restricted key and a full secret key is the account
owner's to make, so both are accepted — but they are not presented as
equivalent, because they are not.
"""

from __future__ import annotations

import logging
from typing import Any, NamedTuple
from uuid import UUID

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.core.config import Settings
from amoeba_api.core.errors import ApplicationError
from amoeba_api.services import secrets as token_secrets

logger = logging.getLogger(__name__)

_STRIPE_API = "https://api.stripe.com/v1"

#: Stripe is a third party on the far side of the internet and this runs inside
#: a request a person is waiting on. Bounded so a Stripe outage cannot hold a
#: connection attempt open until the client gives up.
_TIMEOUT_SECONDS = 10.0

#: The reads this integration actually needs, each probed with a `limit=1` call
#: so a restricted key's real permissions are observed rather than guessed.
#: Ordered by how much the integration depends on them.
_PROBES: tuple[tuple[str, str], ...] = (
    ("payouts", "/payouts"),
    ("balance_transactions", "/balance_transactions"),
    ("charges", "/charges"),
)


class StripeKeyRejected(ApplicationError):
    """The key cannot be used, and the reason is worth reading."""

    def __init__(self, detail: str, *, problem_type: str = "stripe-key-rejected") -> None:
        super().__init__(
            status_code=422,
            problem_type=problem_type,
            title="That Stripe key could not be used",
            detail=detail,
        )


class KeyShape(NamedTuple):
    """What a key's own prefix says about it, before Stripe is asked anything."""

    kind: str  # 'restricted' | 'secret'
    mode: str  # 'test' | 'live'


class VerifiedKey(NamedTuple):
    """A key Stripe accepted, and what it was observed to reach."""

    shape: KeyShape
    stripe_account_id: str | None
    account_name: str | None
    granted_reads: list[str]


def classify_key(api_key: str) -> KeyShape:
    """Read kind and mode off the prefix Stripe guarantees.

    Publishable keys are called out separately: `pk_` is the one wrong key
    someone is actually likely to paste, because it is the key that appears in
    their own front-end code, and "invalid API key" would send them looking for
    a typo instead of a different key.
    """
    key = api_key.strip()
    if not key:
        raise StripeKeyRejected("Paste a Stripe secret or restricted key to connect.")
    if key.startswith(("pk_test_", "pk_live_")):
        raise StripeKeyRejected(
            "That is a publishable key, which can only identify your account, not "
            "read from it. Amoeba needs a secret key (sk_) or — better — a "
            "restricted key (rk_) with read access.",
            problem_type="stripe-publishable-key",
        )
    for prefix, kind, mode in (
        ("rk_live_", "restricted", "live"),
        ("rk_test_", "restricted", "test"),
        ("sk_live_", "secret", "live"),
        ("sk_test_", "secret", "test"),
    ):
        if key.startswith(prefix):
            return KeyShape(kind=kind, mode=mode)
    raise StripeKeyRejected(
        "That does not look like a Stripe API key. Keys begin with sk_ or rk_, "
        "followed by test or live.",
        problem_type="stripe-key-unrecognised",
    )


def _auth(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"}


def _stripe_message(response: httpx.Response) -> str | None:
    try:
        payload = response.json()
    except ValueError:
        return None
    error = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(error, dict):
        message = error.get("message")
        if isinstance(message, str) and message.strip():
            return message.strip()
    return None


async def verify_key(api_key: str) -> VerifiedKey:
    """Confirm the key works and find out what it can read.

    Never stores anything. A key that fails here is never written, so a rejected
    attempt leaves no trace of the credential behind.
    """
    shape = classify_key(api_key)

    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS) as client:
            account = await client.get(f"{_STRIPE_API}/account", headers=_auth(api_key))

            if account.status_code == 401:
                raise StripeKeyRejected(
                    _stripe_message(account)
                    or "Stripe rejected that key. Check it was copied whole and has "
                    "not been revoked.",
                    problem_type="stripe-key-invalid",
                )

            stripe_account_id: str | None = None
            account_name: str | None = None
            if account.status_code == 200:
                body = account.json()
                stripe_account_id = body.get("id")
                settings_block = body.get("settings") or {}
                dashboard = settings_block.get("dashboard") or {}
                account_name = (
                    body.get("business_profile", {}).get("name")
                    or dashboard.get("display_name")
                    or body.get("email")
                )
            elif account.status_code != 403:
                # 403 is expected and fine: a restricted key without the Account
                # permission still works for everything this integration needs.
                raise StripeKeyRejected(
                    _stripe_message(account)
                    or f"Stripe returned {account.status_code} when checking that key.",
                    problem_type="stripe-verification-failed",
                )

            granted: list[str] = []
            for name, path in _PROBES:
                probe = await client.get(
                    f"{_STRIPE_API}{path}", headers=_auth(api_key), params={"limit": 1}
                )
                if probe.status_code == 200:
                    granted.append(name)
                elif probe.status_code == 401:
                    raise StripeKeyRejected(
                        "Stripe rejected that key.", problem_type="stripe-key-invalid"
                    )
                # 403 means this restricted key simply lacks that permission,
                # which is a fact to report, not a failure to connect on.
    except httpx.HTTPError as exc:
        # Stripe being unreachable is not a bad key, and saying so would send
        # someone to rotate a credential that is perfectly fine.
        logger.warning("Stripe verification could not reach Stripe: %s", exc)
        raise ApplicationError(
            status_code=503,
            problem_type="stripe-unreachable",
            title="Stripe could not be reached",
            detail="Stripe did not respond, so the key could not be checked. Nothing "
            "was saved. Try again in a moment.",
        ) from exc

    if not granted:
        raise StripeKeyRejected(
            "That key works, but it cannot read payouts, balance transactions or "
            "charges, so there is nothing Amoeba could do with it. Grant it read "
            "access to those in the Stripe dashboard and connect again.",
            problem_type="stripe-key-no-permissions",
        )

    return VerifiedKey(
        shape=shape,
        stripe_account_id=stripe_account_id,
        account_name=account_name,
        granted_reads=granted,
    )


async def connect(
    session: AsyncSession,
    settings: Settings,
    *,
    business_id: UUID,
    api_key: str,
) -> dict[str, Any]:
    """Verify a key and store it encrypted, replacing any existing connection."""
    verified = await verify_key(api_key)

    # Replacing rather than adding: a business has one Stripe account here, and
    # the old row is retired instead of deleted so the audit trail survives.
    await session.execute(text("""
        UPDATE amoeba.stripe_connections
        SET status = 'disconnected', disconnected_at = now(), updated_at = now()
        WHERE business_id = :bid AND status <> 'disconnected'
    """), {"bid": business_id})

    params = {
        "bid": business_id,
        "api_key": api_key,
        "last4": api_key.strip()[-4:],
        "kind": verified.shape.kind,
        "mode": verified.shape.mode,
        "account_id": verified.stripe_account_id,
        "account_name": verified.account_name,
        "reads": verified.granted_reads,
        **token_secrets.token_key_params(settings),
    }
    row = (await session.execute(text(f"""
        INSERT INTO amoeba.stripe_connections (
            business_id, api_key_encrypted, key_last4, key_kind, key_mode,
            stripe_account_id, account_name, granted_reads, status, verified_at
        ) VALUES (
            :bid, {token_secrets.encrypt_token_sql("api_key")}, :last4, :kind, :mode,
            :account_id, :account_name, :reads, 'active', now()
        )
        RETURNING id, key_last4, key_kind, key_mode, stripe_account_id,
                  account_name, granted_reads, status, last_error, verified_at,
                  created_at
    """), params)).mappings().one()
    return dict(row)


async def get_connection(
    session: AsyncSession, *, business_id: UUID
) -> dict[str, Any] | None:
    """The current connection, without the key.

    The key is deliberately absent from this projection. A status endpoint has
    no use for it, and a credential that is never selected cannot be leaked by
    a response model that forgets to exclude it.
    """
    row = (await session.execute(text("""
        SELECT id, key_last4, key_kind, key_mode, stripe_account_id, account_name,
               granted_reads, status, last_error, verified_at, created_at
        FROM amoeba.stripe_connections
        WHERE business_id = :bid AND status <> 'disconnected'
        ORDER BY created_at DESC
        LIMIT 1
    """), {"bid": business_id})).mappings().one_or_none()
    return dict(row) if row is not None else None


async def get_api_key(
    session: AsyncSession, settings: Settings, *, business_id: UUID
) -> str:
    """Decrypt the key for a sync. The only place the key leaves the database."""
    row = (await session.execute(text(f"""
        SELECT {token_secrets.decrypt_token_sql("api_key_encrypted")} AS api_key
        FROM amoeba.stripe_connections
        WHERE business_id = :bid AND status = 'active'
        ORDER BY created_at DESC
        LIMIT 1
    """), {"bid": business_id, **token_secrets.token_key_params(settings)})).mappings().one_or_none()
    if row is None or not row["api_key"]:
        raise ApplicationError(
            status_code=409,
            problem_type="stripe-not-connected",
            title="Stripe is not connected",
            detail="Connect a Stripe key for this business first.",
        )
    return str(row["api_key"])


async def disconnect(session: AsyncSession, *, business_id: UUID) -> None:
    """Forget the key.

    The row is kept for the audit trail but the credential itself is destroyed,
    because a disconnected connection has no business holding a working key —
    "disconnected" should mean the secret is gone, not merely unused.
    """
    await session.execute(text("""
        UPDATE amoeba.stripe_connections
        SET status = 'disconnected',
            disconnected_at = now(),
            updated_at = now(),
            api_key_encrypted = ''::bytea,
            granted_reads = '{}'
        WHERE business_id = :bid AND status <> 'disconnected'
    """), {"bid": business_id})
