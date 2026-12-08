"""Row-locked, business-scoped document number allocation."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def allocate_document_number(
    session: AsyncSession,
    *,
    business_id: UUID,
    sequence_key: str,
    prefix: str,
    padding: int = 6,
) -> str:
    """Allocate the next document number without committing the transaction."""
    parameters = {
        "business_id": business_id,
        "sequence_key": sequence_key,
        "prefix": prefix,
        "padding": padding,
    }
    await session.execute(
        text(
            """
            INSERT INTO amoeba.business_sequences (
                business_id, sequence_key, prefix, next_value, padding
            )
            VALUES (:business_id, :sequence_key, :prefix, 1, :padding)
            ON CONFLICT (business_id, sequence_key) DO NOTHING
            """
        ),
        parameters,
    )
    sequence = (
        await session.execute(
            text(
                """
                SELECT next_value, prefix, padding
                FROM amoeba.business_sequences
                WHERE business_id = :business_id
                  AND sequence_key = :sequence_key
                FOR UPDATE
                """
            ),
            parameters,
        )
    ).mappings().one()
    await session.execute(
        text(
            """
            UPDATE amoeba.business_sequences
            SET next_value = :next_value,
                updated_at = now()
            WHERE business_id = :business_id
              AND sequence_key = :sequence_key
            """
        ),
        {
            "business_id": business_id,
            "sequence_key": sequence_key,
            "next_value": sequence["next_value"] + 1,
        },
    )
    return f"{sequence['prefix']}{sequence['next_value']:0{sequence['padding']}d}"
