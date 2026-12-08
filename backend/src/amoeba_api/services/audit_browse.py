"""Reading the audit trail back: filter, page and export.

The writer lives in `services/audit.py` and is the only thing that ever puts a
row into `amoeba.audit_events`. This module only reads — the table is
append-only, guarded by a trigger that rejects UPDATE and DELETE, and nothing
here offers a path around that.

Paging is keyset on `append_sequence`, not on `(occurred_at, id)`. The writer
assigns each business a gap-free, strictly increasing sequence under a row lock
and forces `occurred_at` to advance with it, so the sequence *is* the order the
events happened in — and a single integer cursor cannot skip or repeat a row
when new events arrive between page loads, which an offset would. The
`(business_id, append_sequence)` unique index from `0024` serves the scan.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200

#: An export is evidence for a person to read, not a replication channel. Past
#: this many rows the right tool is a narrower filter, and the file says so
#: rather than silently stopping.
EXPORT_ROW_LIMIT = 10_000

ACTOR_TYPES = ("user", "agent", "system")
RISK_LEVELS = ("low", "medium", "high", "critical")


@dataclass(frozen=True)
class AuditFilters:
    actor: UUID | None = None
    actor_type: str | None = None
    action: str | None = None
    resource_type: str | None = None
    risk: str | None = None
    occurred_from: datetime | None = None
    occurred_to: datetime | None = None

    def as_dict(self) -> dict[str, str]:
        """The filters that were applied, for echoing back and for the export's
        own audit record."""
        values = {
            "actor": self.actor,
            "actor_type": self.actor_type,
            "action": self.action,
            "resource_type": self.resource_type,
            "risk": self.risk,
            "from": self.occurred_from.isoformat() if self.occurred_from else None,
            "to": self.occurred_to.isoformat() if self.occurred_to else None,
        }
        return {key: str(value) for key, value in values.items() if value is not None}


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _utc(value: datetime) -> datetime:
    """A timestamp without an offset is taken to be UTC, never server-local."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _where(filters: AuditFilters, parameters: dict[str, Any]) -> str:
    clauses = ["e.business_id = :business_id"]
    if filters.actor is not None:
        clauses.append("(e.actor_user_id = :actor OR e.actor_agent_id = :actor)")
        parameters["actor"] = filters.actor
    if filters.actor_type:
        clauses.append("e.actor_type = :actor_type")
        parameters["actor_type"] = filters.actor_type
    if filters.action:
        # Prefix, so `invoice` finds `invoice.create`, `invoice.void`, … — the
        # way someone who does not know the exact key actually looks.
        clauses.append("e.action_key ILIKE :action ESCAPE '\\'")
        parameters["action"] = f"{_escape_like(filters.action.strip())}%"
    if filters.resource_type:
        clauses.append("e.resource_type = :resource_type")
        parameters["resource_type"] = filters.resource_type.strip()
    if filters.risk:
        clauses.append("e.risk_level = :risk")
        parameters["risk"] = filters.risk
    if filters.occurred_from is not None:
        clauses.append("e.occurred_at >= :occurred_from")
        parameters["occurred_from"] = _utc(filters.occurred_from)
    if filters.occurred_to is not None:
        clauses.append("e.occurred_at < :occurred_to")
        parameters["occurred_to"] = _utc(filters.occurred_to)
    return " AND ".join(clauses)


_SELECT = """
    SELECT
        e.id,
        e.append_sequence,
        e.occurred_at,
        e.actor_type,
        e.actor_user_id,
        e.actor_agent_id,
        CASE
            WHEN e.actor_agent_id IS NOT NULL THEN agent.name
            WHEN e.actor_user_id IS NOT NULL THEN profile.display_name
        END AS actor_name,
        e.action_key,
        e.resource_type,
        e.resource_id,
        e.risk_level,
        e.request_id,
        e.before_state,
        e.after_state,
        e.metadata
    FROM amoeba.audit_events AS e
    LEFT JOIN amoeba.user_profiles AS profile
      ON profile.id = e.actor_user_id
    LEFT JOIN amoeba.agents AS agent
      ON agent.business_id = e.business_id
     AND agent.id = e.actor_agent_id
"""


def _actor_name(row: Any) -> str:
    if row["actor_name"]:
        return row["actor_name"]
    if row["actor_type"] == "system":
        return "System"
    if row["actor_agent_id"] is not None:
        return "Unknown agent"
    if row["actor_user_id"] is not None:
        return "Unknown person"
    return str(row["actor_type"]).capitalize()


def _shape(row: Any) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "sequence": row["append_sequence"],
        "occurred_at": row["occurred_at"].isoformat(),
        "actor_type": row["actor_type"],
        "actor_id": str(row["actor_agent_id"] or row["actor_user_id"])
        if (row["actor_agent_id"] or row["actor_user_id"])
        else None,
        "actor_name": _actor_name(row),
        "action_key": row["action_key"],
        "resource_type": row["resource_type"],
        "resource_id": str(row["resource_id"]) if row["resource_id"] else None,
        "risk_level": row["risk_level"],
        "request_id": row["request_id"],
        "before_state": row["before_state"],
        "after_state": row["after_state"],
        "metadata": row["metadata"] or {},
    }


async def _fetch(
    session: AsyncSession,
    *,
    business_id: UUID,
    filters: AuditFilters,
    before: int | None,
    limit: int,
) -> list[Any]:
    parameters: dict[str, Any] = {"business_id": business_id, "limit": limit}
    where = _where(filters, parameters)
    if before is not None:
        where += " AND e.append_sequence < :before"
        parameters["before"] = before
    sql = f"{_SELECT} WHERE {where} ORDER BY e.append_sequence DESC LIMIT :limit"
    return list((await session.execute(text(sql), parameters)).mappings().all())


def clamp_limit(limit: int | None) -> int:
    if limit is None:
        return DEFAULT_PAGE_SIZE
    return max(1, min(MAX_PAGE_SIZE, limit))


async def list_audit_events(
    session: AsyncSession,
    *,
    business_id: UUID,
    filters: AuditFilters,
    before: int | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """One page, newest first, and the cursor for the next — or None at the end."""
    page_size = clamp_limit(limit)
    rows = await _fetch(
        session,
        business_id=business_id,
        filters=filters,
        before=before,
        limit=page_size + 1,
    )
    has_more = len(rows) > page_size
    rows = rows[:page_size]
    return {
        "events": [_shape(row) for row in rows],
        "next_cursor": str(rows[-1]["append_sequence"]) if has_more and rows else None,
        "limit": page_size,
        "filters": filters.as_dict(),
    }


# ── Export ────────────────────────────────────────────────────────────────────

EXPORT_COLUMNS = (
    "sequence",
    "occurred_at",
    "actor_type",
    "actor_id",
    "actor_name",
    "action_key",
    "resource_type",
    "resource_id",
    "risk_level",
    "request_id",
    "before_state",
    "after_state",
    "metadata",
)

#: A spreadsheet treats a cell beginning with any of these as a formula. An
#: audit row carries text that users and agents wrote — vendor names, memo
#: lines, email subjects — so without this an export is a way to run a formula
#: on the machine of whoever opens it.
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def neutralise_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        value = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    text_value = str(value)
    if text_value.startswith(_FORMULA_PREFIXES):
        return "'" + text_value
    return text_value


async def export_rows(
    session: AsyncSession,
    *,
    business_id: UUID,
    filters: AuditFilters,
) -> tuple[list[dict[str, Any]], bool]:
    """Up to `EXPORT_ROW_LIMIT` events, newest first, and whether more exist."""
    rows = await _fetch(
        session,
        business_id=business_id,
        filters=filters,
        before=None,
        limit=EXPORT_ROW_LIMIT + 1,
    )
    truncated = len(rows) > EXPORT_ROW_LIMIT
    return [_shape(row) for row in rows[:EXPORT_ROW_LIMIT]], truncated


def render_csv(events: list[dict[str, Any]], *, truncated: bool) -> Iterator[str]:
    """CSV text in chunks, header first, with a trailing note when capped."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")

    def flush() -> str:
        chunk = buffer.getvalue()
        buffer.seek(0)
        buffer.truncate(0)
        return chunk

    writer.writerow(EXPORT_COLUMNS)
    yield flush()
    for index, event in enumerate(events, start=1):
        writer.writerow([neutralise_cell(event[column]) for column in EXPORT_COLUMNS])
        if index % 500 == 0:
            yield flush()
    if truncated:
        writer.writerow(
            [
                f"# Truncated: this export stops at {EXPORT_ROW_LIMIT:,} rows "
                "(newest first). Narrow the filters to export the rest."
            ]
        )
    yield flush()
