"""Transactional idempotency helpers for mutation endpoints."""

from dataclasses import dataclass
from enum import Enum
from hashlib import sha256
import json
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.core.errors import ApplicationError


class IdempotencyDisposition(str, Enum):
    NEW = "new"
    REPLAY = "replay"
    IN_PROGRESS = "in_progress"


@dataclass(frozen=True)
class IdempotencyState:
    """The persisted state associated with one mutation request."""

    id: UUID
    business_id: UUID
    status_code: int | None
    response_body: dict[str, Any] | None
    disposition: IdempotencyDisposition


def _request_hash(request_body: dict[str, Any]) -> bytes:
    canonical_body = json.dumps(
        request_body,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return sha256(canonical_body.encode("utf-8")).digest()


def _state(row: Any, disposition: IdempotencyDisposition) -> IdempotencyState:
    return IdempotencyState(
        id=row["id"],
        business_id=row["business_id"],
        status_code=row["response_status"],
        response_body=row["response_body"],
        disposition=disposition,
    )


async def begin_idempotent_request(
    session: AsyncSession,
    *,
    business_id: UUID,
    scope: str,
    idempotency_key: str,
    request_body: dict[str, Any],
) -> IdempotencyState:
    """Create, replay, or report an incomplete idempotent request.

    A committed key without a response is ``IN_PROGRESS``. Callers must not
    re-execute that mutation; they can return a 409 or use an explicit
    recovery workflow.
    """
    request_hash = _request_hash(request_body)
    parameters = {
        "business_id": business_id,
        "scope": scope,
        "idempotency_key": idempotency_key,
        "request_hash": request_hash,
    }
    created = (
        await session.execute(
            text(
                """
                INSERT INTO amoeba.idempotency_keys (
                    business_id, scope, idempotency_key, request_hash, expires_at
                )
                VALUES (
                    :business_id, :scope, :idempotency_key, :request_hash,
                    now() + interval '24 hours'
                )
                ON CONFLICT (business_id, scope, idempotency_key) DO NOTHING
                RETURNING id, business_id, response_status, response_body
                """
            ),
            parameters,
        )
    ).mappings().one_or_none()
    if created is not None:
        return _state(created, IdempotencyDisposition.NEW)

    existing = (
        await session.execute(
            text(
                """
                SELECT id, business_id, request_hash, response_status, response_body
                FROM amoeba.idempotency_keys
                WHERE business_id = :business_id
                  AND scope = :scope
                  AND idempotency_key = :idempotency_key
                FOR UPDATE
                """
            ),
            parameters,
        )
    ).mappings().one()
    if existing["request_hash"] != request_hash:
        raise ApplicationError(
            status_code=409,
            problem_type="idempotency-conflict",
            title="Idempotency key conflict",
            detail="The idempotency key was already used with a different request.",
        )
    disposition = (
        IdempotencyDisposition.REPLAY
        if existing["response_status"] is not None
        and existing["response_body"] is not None
        else IdempotencyDisposition.IN_PROGRESS
    )
    return _state(existing, disposition)


async def complete_idempotent_request(
    session: AsyncSession,
    state: IdempotencyState,
    *,
    status_code: int,
    response_body: dict[str, Any],
) -> None:
    """Store a response exactly once within the state business's tenant scope."""
    if state.disposition is IdempotencyDisposition.IN_PROGRESS:
        raise ApplicationError(
            status_code=409,
            problem_type="idempotency-in-progress",
            title="Idempotency request is in progress",
            detail="An incomplete committed request requires explicit recovery.",
        )
    completed = await session.execute(
        text(
            """
            UPDATE amoeba.idempotency_keys
            SET response_status = :status_code,
                response_body = CAST(:response_body AS jsonb)
            WHERE id = :id
              AND business_id = :business_id
              AND response_status IS NULL
              AND response_body IS NULL
            """
        ),
        {
            "id": state.id,
            "business_id": state.business_id,
            "status_code": status_code,
            "response_body": json.dumps(response_body),
        },
    )
    if completed.rowcount != 1:
        raise ApplicationError(
            status_code=409,
            problem_type="idempotency-completed",
            title="Idempotency request already completed",
            detail="The idempotency request cannot be completed again in this tenant.",
        )
