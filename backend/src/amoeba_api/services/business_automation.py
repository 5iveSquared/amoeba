"""Per-business switches for what Amoeba does on its own.

Two things act for a business without a person asking: payment reminders that
email its customers and vendors, and the in-house agents (AP clerk,
collections, month-end close) that the task runner starts. A business where
Claude does that work through the connector turns both off, so nothing mails a
customer on a schedule and nothing drafts alongside Claude.

The switches live in `business_settings` under the `automation` namespace:

    {"auto_reminders": false, "inhouse_agents": false}

A business with no row, or a row without the key, keeps today's behaviour: on.
Read under the business's own tenant context, like any other setting.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

NAMESPACE = "automation"
AUTO_REMINDERS = "auto_reminders"
INHOUSE_AGENTS = "inhouse_agents"


async def enabled(session: AsyncSession, *, business_id: UUID, key: str) -> bool:
    """Whether `key` is on for the business; on unless explicitly turned off."""
    settings = (await session.execute(
        text(
            """
            SELECT settings
            FROM amoeba.business_settings
            WHERE business_id = :business_id
              AND namespace = :namespace
              AND archived_at IS NULL
            """
        ),
        {"business_id": business_id, "namespace": NAMESPACE},
    )).scalar_one_or_none()
    if not settings:
        return True
    # Only an explicit false turns it off; a missing or odd value never
    # silently stops a business's work.
    return settings.get(key) is not False
