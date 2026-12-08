"""Append-only, per-business ordered audit events."""

from datetime import UTC
from hashlib import sha256
import json
from typing import Any, Mapping
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.auth.claims import Principal


AUDIT_HASH_FORMAT = "amoeba.audit-event/v1"


def _value(value: Any) -> str | None:
    return str(value) if value is not None else None


def _canonical_audit_event(row: Mapping[str, Any]) -> bytes:
    """Serialize every immutable stored field except its derived event hash."""
    authoritative_row = {
        "action_key": row["action_key"],
        "actor_agent_id": _value(row["actor_agent_id"]),
        "actor_type": row["actor_type"],
        "actor_user_id": _value(row["actor_user_id"]),
        "after_state": row["after_state"],
        "append_sequence": row["append_sequence"],
        "before_state": row["before_state"],
        "business_id": _value(row["business_id"]),
        "format": AUDIT_HASH_FORMAT,
        "hash_format": row["hash_format"],
        "id": _value(row["id"]),
        "ip_address": _value(row["ip_address"]),
        "metadata": row["metadata"],
        "occurred_at": row["occurred_at"]
        .astimezone(UTC)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z"),
        "previous_hash": row["previous_hash"].hex()
        if row["previous_hash"] is not None
        else None,
        "request_id": row["request_id"],
        "resource_id": _value(row["resource_id"]),
        "resource_type": row["resource_type"],
        "risk_level": row["risk_level"],
        "user_agent": row["user_agent"],
    }
    return json.dumps(
        authoritative_row,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


async def _next_occurred_at(session: AsyncSession, previous_occurred_at: Any) -> Any:
    return (
        await session.execute(
            text(
                """
                SELECT GREATEST(
                    clock_timestamp(),
                    COALESCE(
                        CAST(:previous_occurred_at AS timestamptz)
                            + interval '1 microsecond',
                        '-infinity'::timestamptz
                    )
                )
                """
            ),
            {"previous_occurred_at": previous_occurred_at},
        )
    ).scalar_one()


async def append_audit_event(
    session: AsyncSession,
    *,
    business_id: UUID,
    principal: Principal | None,
    action_key: str,
    resource_type: str,
    resource_id: UUID,
    before_state: dict[str, Any] | None,
    after_state: dict[str, Any] | None,
    request_id: str,
    actor_agent_id: UUID | None = None,
) -> UUID:
    """Append an ordered event without committing the caller's transaction.

    The actor is a person (`principal`) or, for work an agent did as itself
    with no person behind it, that agent (`actor_agent_id`). Exactly one.
    """
    if (principal is None) == (actor_agent_id is None):
        raise ValueError("An audit event needs exactly one actor: a principal or an agent.")
    # NO KEY UPDATE serialises appenders per business exactly as UPDATE does
    # (the two conflict with each other) but not with the FOR KEY SHARE any
    # insert referencing the business takes. A scheduled job that Claude runs
    # for a person writes its audit events while that call's own transaction,
    # which has inserted its run record, is still open: under FOR UPDATE the
    # job waited on the call, and the call on the job.
    await session.execute(
        text("SELECT id FROM amoeba.businesses WHERE id = :business_id FOR NO KEY UPDATE"),
        {"business_id": business_id},
    )
    previous = (
        await session.execute(
            text(
                """
                SELECT append_sequence, occurred_at, event_hash
                FROM amoeba.audit_events
                WHERE business_id = :business_id
                ORDER BY append_sequence DESC
                LIMIT 1
                FOR UPDATE
                """
            ),
            {"business_id": business_id},
        )
    ).mappings().one_or_none()
    occurred_at = await _next_occurred_at(
        session,
        previous["occurred_at"] if previous is not None else None,
    )
    event_id = uuid4()
    row = {
        "id": event_id,
        "business_id": business_id,
        "append_sequence": (previous["append_sequence"] + 1)
        if previous is not None
        else 1,
        "occurred_at": occurred_at,
        "hash_format": AUDIT_HASH_FORMAT,
        "actor_type": "user" if principal is not None else "agent",
        "actor_user_id": principal.profile_id if principal is not None else None,
        "actor_agent_id": actor_agent_id,
        "action_key": action_key,
        "resource_type": resource_type,
        "resource_id": resource_id,
        "risk_level": "low",
        "request_id": request_id,
        "ip_address": None,
        "user_agent": None,
        "before_state": before_state,
        "after_state": after_state,
        "metadata": {},
        "previous_hash": previous["event_hash"] if previous is not None else None,
    }
    row["event_hash"] = sha256(_canonical_audit_event(row)).digest()
    await session.execute(
        text(
            """
            INSERT INTO amoeba.audit_events (
                id, business_id, append_sequence, occurred_at, actor_type,
                actor_user_id, actor_agent_id, action_key, resource_type,
                resource_id, risk_level, request_id, ip_address, user_agent,
                before_state, after_state, metadata, previous_hash, event_hash,
                hash_format
            )
            VALUES (
                :id, :business_id, :append_sequence, :occurred_at, :actor_type,
                :actor_user_id, :actor_agent_id, :action_key, :resource_type,
                :resource_id, :risk_level, :request_id, :ip_address, :user_agent,
                CAST(:before_state AS jsonb), CAST(:after_state AS jsonb),
                CAST(:metadata AS jsonb), :previous_hash, :event_hash,
                :hash_format
            )
            """
        ),
        {
            **row,
            "before_state": json.dumps(before_state) if before_state is not None else None,
            "after_state": json.dumps(after_state) if after_state is not None else None,
            "metadata": json.dumps(row["metadata"]),
        },
    )
    return event_id
