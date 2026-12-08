"""Tenant-scoped customer and vendor party operations."""

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import BusinessAccess
from amoeba_api.auth.claims import Principal
from amoeba_api.core.errors import ApplicationError
from amoeba_api.schemas.parties import (
    PartyAddress,
    PartyArchive,
    PartyContact,
    PartyCreate,
    PartyDetail,
    PartyPatch,
    PartySummary,
)
from amoeba_api.services.audit import append_audit_event
from amoeba_api.services.idempotency import (
    IdempotencyDisposition,
    begin_idempotent_request,
    complete_idempotent_request,
)


PartyRole = Literal["customer", "vendor"]


@dataclass(frozen=True)
class PartyListPage:
    items: list[PartySummary]
    has_more: bool


PARTY_ROW_SQL = text(
    """
    SELECT
        p.id, p.party_type, p.display_name, p.legal_name, p.notes, p.version,
        p.source_metadata <> '{}'::jsonb AS is_imported,
        COALESCE(
            ARRAY(
                SELECT pr.role_key
                FROM amoeba.party_roles AS pr
                WHERE pr.business_id = p.business_id
                  AND pr.party_id = p.id
                  AND pr.active
                ORDER BY pr.role_key
            ),
            ARRAY[]::text[]
        ) AS roles
    FROM amoeba.parties AS p
    WHERE p.business_id = :business_id
      AND p.id = :party_id
      AND p.status = 'active'
      AND p.archived_at IS NULL
      AND (
          CAST(:role_key AS text) IS NULL
          OR EXISTS (
              SELECT 1
              FROM amoeba.party_roles AS requested_role
              WHERE requested_role.business_id = p.business_id
                AND requested_role.party_id = p.id
                AND requested_role.role_key = :role_key
                AND requested_role.active
          )
      )
    """
)


PARTY_LIST_SQL = text(
    """
    SELECT
        p.id, p.party_type, p.display_name, p.legal_name, p.version,
        p.source_metadata <> '{}'::jsonb AS is_imported,
        COALESCE(
            ARRAY(
                SELECT all_roles.role_key
                FROM amoeba.party_roles AS all_roles
                WHERE all_roles.business_id = p.business_id
                  AND all_roles.party_id = p.id
                  AND all_roles.active
                ORDER BY all_roles.role_key
            ),
            ARRAY[]::text[]
        ) AS roles
    FROM amoeba.parties AS p
    WHERE p.business_id = :business_id
      AND p.status = 'active'
      AND p.archived_at IS NULL
      AND (
          CAST(:search AS text) IS NULL
          OR p.display_name ILIKE '%' || :search || '%'
      )
      AND EXISTS (
          SELECT 1
          FROM amoeba.party_roles AS requested_role
          WHERE requested_role.business_id = p.business_id
            AND requested_role.party_id = p.id
            AND requested_role.role_key = :role_key
            AND requested_role.active
      )
      AND (
          CAST(:cursor_display_name AS text) IS NULL
          OR (p.display_name, p.id) > (
              :cursor_display_name,
              CAST(:cursor_party_id AS uuid)
          )
      )
    ORDER BY p.display_name, p.id
    LIMIT :fetch_limit
    """
)


PARTY_CONTACTS_SQL = text(
    """
    SELECT contact_type, value, is_primary
    FROM amoeba.party_contacts
    WHERE business_id = :business_id
      AND party_id = :party_id
      AND archived_at IS NULL
    ORDER BY is_primary DESC, contact_type, id
    """
)


PARTY_ADDRESS_SQL = text(
    """
    SELECT line1, line2, city, region, postal_code, country_code
    FROM amoeba.addresses
    WHERE business_id = :business_id
      AND party_id = :party_id
      AND is_primary
      AND archived_at IS NULL
    """
)


def _not_found() -> ApplicationError:
    return ApplicationError(
        status_code=404,
        problem_type="party-not-found",
        title="Party not found",
        detail="The requested party is not available in this business.",
    )


def _imported_read_only() -> ApplicationError:
    return ApplicationError(
        status_code=409,
        problem_type="imported-party-read-only",
        title="Imported party is read-only",
        detail="Imported parties are read-only and cannot be changed in UAT.",
    )


def _version_conflict() -> ApplicationError:
    return ApplicationError(
        status_code=409,
        problem_type="party-version-conflict",
        title="Party version conflict",
        detail="The party was changed by another request. Refresh and try again.",
    )


def _summary(row: dict, *, can_write: bool = True) -> PartySummary:
    return PartySummary(
        id=row["id"],
        party_type=row["party_type"],
        display_name=row["display_name"],
        legal_name=row["legal_name"],
        roles=list(row["roles"]),
        version=row["version"],
        is_imported=row["is_imported"],
        can_edit=can_write and not row["is_imported"],
    )


async def list_parties(
    session: AsyncSession,
    *,
    business_id: UUID,
    role: PartyRole,
    search: str | None = None,
    can_write: bool = True,
    cursor: tuple[str, UUID] | None = None,
    limit: int = 100,
) -> PartyListPage:
    if not 1 <= limit <= 100:
        raise ValueError("Party list limit must be between 1 and 100.")
    result = await session.execute(
        PARTY_LIST_SQL,
        {
            "business_id": business_id,
            "role_key": role,
            "search": search,
            "cursor_display_name": cursor[0] if cursor is not None else None,
            "cursor_party_id": cursor[1] if cursor is not None else None,
            "fetch_limit": limit + 1,
        },
    )
    items = [
        _summary(dict(row), can_write=can_write) for row in result.mappings().all()
    ]
    return PartyListPage(items=items[:limit], has_more=len(items) > limit)


async def get_party_detail(
    session: AsyncSession,
    *,
    business_id: UUID,
    party_id: UUID,
    role: PartyRole | None,
    can_write: bool = True,
) -> PartyDetail:
    row = (
        await session.execute(
            PARTY_ROW_SQL,
            {"business_id": business_id, "party_id": party_id, "role_key": role},
        )
    ).mappings().one_or_none()
    if row is None:
        raise _not_found()
    summary = _summary(dict(row), can_write=can_write)
    contacts = (
        await session.execute(
            PARTY_CONTACTS_SQL, {"business_id": business_id, "party_id": party_id}
        )
    ).mappings().all()
    address = (
        await session.execute(
            PARTY_ADDRESS_SQL, {"business_id": business_id, "party_id": party_id}
        )
    ).mappings().one_or_none()
    return PartyDetail(
        **summary.model_dump(),
        notes=row["notes"],
        contacts=[PartyContact.model_validate(dict(contact)) for contact in contacts],
        address=PartyAddress.model_validate(dict(address)) if address is not None else None,
    )


async def _append_party_audit(
    session: AsyncSession,
    *,
    business_id: UUID,
    principal: Principal,
    action_key: str,
    party: PartyDetail,
    before_state: dict | None,
    request_id: str,
) -> None:
    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key=action_key,
        resource_type="party",
        resource_id=party.id,
        before_state=before_state,
        after_state=party.model_dump(mode="json"),
        request_id=request_id,
    )


async def create_party(
    session: AsyncSession,
    *,
    access: BusinessAccess,
    role: PartyRole,
    payload: PartyCreate,
    idempotency_key: str,
    principal: Principal,
    request_id: str,
) -> tuple[int, dict]:
    """Create one user-owned party and its requested role without committing."""
    # Vendors must carry an email: it is the remittance/bill-correspondence
    # address the AP flows send to. The equivalent guard on the update path
    # below (`update_party`) refuses to clear it for the same reason, and the
    # form marks the field required for vendors.
    if role == "vendor" and not (payload.email or "").strip():
        raise ApplicationError(
            status_code=422,
            problem_type="validation-error",
            title="Validation failed",
            detail="One or more request values are invalid.",
            errors=[
                {
                    "location": ["body", "email"],
                    "message": "Email is required for vendors.",
                    "type": "value_error.missing",
                }
            ],
        )
    business_id = access.business.id
    request_body = payload.model_dump(mode="json", exclude_none=True)
    state = await begin_idempotent_request(
        session,
        business_id=business_id,
        scope=f"{role}.create",
        idempotency_key=idempotency_key,
        request_body=request_body,
    )
    if state.disposition is IdempotencyDisposition.REPLAY:
        return state.status_code or 201, state.response_body or {}
    if state.disposition is IdempotencyDisposition.IN_PROGRESS:
        raise ApplicationError(
            status_code=409,
            problem_type="idempotency-in-progress",
            title="Idempotency request is in progress",
            detail="An incomplete committed request requires explicit recovery.",
        )

    party_id = (
        await session.execute(
            text(
                """
                INSERT INTO amoeba.parties (
                    business_id, party_type, display_name, legal_name, notes,
                    created_by_user_id
                )
                VALUES (
                    :business_id, :party_type, :display_name, :legal_name, :notes,
                    :created_by_user_id
                )
                RETURNING id
                """
            ),
            {
                "business_id": business_id,
                "party_type": payload.party_type,
                "display_name": payload.display_name,
                "legal_name": payload.legal_name,
                "notes": payload.notes,
                "created_by_user_id": principal.profile_id,
            },
        )
    ).scalar_one()
    await session.execute(
        text(
            """
            INSERT INTO amoeba.party_roles (business_id, party_id, role_key)
            VALUES (:business_id, :party_id, :role_key)
            """
        ),
        {"business_id": business_id, "party_id": party_id, "role_key": role},
    )
    primary_set = False
    for contact_type, value in (
        ("email", payload.email),
        ("phone", payload.phone),
        ("mobile", payload.mobile),
        ("website", payload.website),
    ):
        if value is None:
            continue
        await session.execute(
            text(
                """
                INSERT INTO amoeba.party_contacts (
                    business_id, party_id, contact_type, value, normalized_value,
                    is_primary
                ) VALUES (
                    :business_id, :party_id, :contact_type, :value, lower(:value),
                    :is_primary
                )
                """
            ),
            {
                "business_id": business_id,
                "party_id": party_id,
                "contact_type": contact_type,
                "value": value,
                "is_primary": not primary_set,
            },
        )
        primary_set = True
    if payload.address is not None:
        await session.execute(
            text(
                """
                INSERT INTO amoeba.addresses (
                    business_id, party_id, line1, line2, city, region, postal_code,
                    country_code, is_primary
                ) VALUES (
                    :business_id, :party_id, :line1, :line2, :city, :region,
                    :postal_code, :country_code, true
                )
                """
            ),
            {"business_id": business_id, "party_id": party_id, **payload.address.model_dump()},
        )
    party = await get_party_detail(
        session, business_id=business_id, party_id=party_id, role=role
    )
    response_body = {"data": party.model_dump(mode="json")}
    await _append_party_audit(
        session,
        business_id=business_id,
        principal=principal,
        action_key=f"{role}.created",
        party=party,
        before_state=None,
        request_id=request_id,
    )
    await complete_idempotent_request(
        session, state, status_code=201, response_body=response_body
    )
    return 201, response_body


async def update_party(
    session: AsyncSession,
    *,
    access: BusinessAccess,
    role: PartyRole,
    party_id: UUID,
    payload: PartyPatch,
    principal: Principal,
    request_id: str,
) -> PartyDetail:
    business_id = access.business.id
    before = await get_party_detail(
        session, business_id=business_id, party_id=party_id, role=role
    )
    if not before.can_edit:
        raise _imported_read_only()
    if (
        role == "vendor"
        and "email" in payload.model_fields_set
        and not (payload.email or "").strip()
    ):
        raise ApplicationError(
            status_code=422,
            problem_type="validation-error",
            title="Validation failed",
            detail="One or more request values are invalid.",
            errors=[
                {
                    "location": ["body", "email"],
                    "message": "Email is required for vendors.",
                    "type": "value_error.missing",
                }
            ],
        )
    changed = await session.execute(
        text(
            """
            UPDATE amoeba.parties
            SET display_name = CASE WHEN :has_display_name THEN :display_name ELSE display_name END,
                legal_name = CASE WHEN :has_legal_name THEN :legal_name ELSE legal_name END,
                notes = CASE WHEN :has_notes THEN :notes ELSE notes END,
                version = version + 1
            WHERE business_id = :business_id
              AND id = :party_id
              AND version = :expected_version
              AND source_metadata = '{}'::jsonb
              AND archived_at IS NULL
            """
        ),
        {
            "business_id": business_id,
            "party_id": party_id,
            "expected_version": payload.expected_version,
            "has_display_name": "display_name" in payload.model_fields_set,
            "display_name": payload.display_name,
            "has_legal_name": "legal_name" in payload.model_fields_set,
            "legal_name": payload.legal_name,
            "has_notes": "notes" in payload.model_fields_set,
            "notes": payload.notes,
        },
    )
    if changed.rowcount != 1:
        raise _version_conflict()
    for contact_type in ("email", "phone", "mobile", "website"):
        if contact_type not in payload.model_fields_set:
            continue
        value = getattr(payload, contact_type)
        contact = (
            await session.execute(
                text(
                    """
                    SELECT id
                    FROM amoeba.party_contacts
                    WHERE business_id = :business_id
                      AND party_id = :party_id
                      AND contact_type = :contact_type
                      AND archived_at IS NULL
                    ORDER BY is_primary DESC, id
                    LIMIT 1
                    """
                ),
                {
                    "business_id": business_id,
                    "party_id": party_id,
                    "contact_type": contact_type,
                },
            )
        ).mappings().one_or_none()
        if contact is None:
            has_primary = (
                await session.execute(
                    text(
                        """
                        SELECT EXISTS (
                            SELECT 1 FROM amoeba.party_contacts
                            WHERE business_id = :business_id AND party_id = :party_id
                              AND is_primary AND archived_at IS NULL
                        )
                        """
                    ),
                    {"business_id": business_id, "party_id": party_id},
                )
            ).scalar_one()
            await session.execute(
                text(
                    """
                    INSERT INTO amoeba.party_contacts (
                        business_id, party_id, contact_type, value, normalized_value,
                        is_primary
                    ) VALUES (
                        :business_id, :party_id, :contact_type, :value, lower(:value),
                        :is_primary
                    )
                    """
                ),
                {
                    "business_id": business_id,
                    "party_id": party_id,
                    "contact_type": contact_type,
                    "value": value,
                    "is_primary": not has_primary,
                },
            )
        else:
            await session.execute(
                text(
                    """
                    UPDATE amoeba.party_contacts
                    SET value = :value, normalized_value = lower(:value), version = version + 1
                    WHERE business_id = :business_id AND id = :contact_id
                    """
                ),
                {"business_id": business_id, "contact_id": contact["id"], "value": value},
            )
    if "address" in payload.model_fields_set and payload.address is not None:
        address = (
            await session.execute(
                text(
                    """
                    SELECT id, line1, line2, city, region, postal_code, country_code
                    FROM amoeba.addresses
                    WHERE business_id = :business_id AND party_id = :party_id
                      AND is_primary AND archived_at IS NULL
                    """
                ),
                {"business_id": business_id, "party_id": party_id},
            )
        ).mappings().one_or_none()
        address_values = payload.address.model_dump(exclude_unset=True)
        if address is None:
            address_values = {
                field: address_values.get(field)
                for field in (
                    "line1",
                    "line2",
                    "city",
                    "region",
                    "postal_code",
                    "country_code",
                )
            }
            await session.execute(
                text(
                    """
                    INSERT INTO amoeba.addresses (
                        business_id, party_id, line1, line2, city, region, postal_code,
                        country_code, is_primary
                    ) VALUES (
                        :business_id, :party_id, :line1, :line2, :city, :region,
                        :postal_code, :country_code, true
                    )
                    """
                ),
                {"business_id": business_id, "party_id": party_id, **address_values},
            )
        else:
            address_values = {
                field: address_values.get(field, address[field])
                for field in (
                    "line1",
                    "line2",
                    "city",
                    "region",
                    "postal_code",
                    "country_code",
                )
            }
            await session.execute(
                text(
                    """
                    UPDATE amoeba.addresses
                    SET line1 = :line1, line2 = :line2, city = :city, region = :region,
                        postal_code = :postal_code, country_code = :country_code,
                        version = version + 1
                    WHERE business_id = :business_id AND id = :address_id
                    """
                ),
                {"business_id": business_id, "address_id": address["id"], **address_values},
            )
    party = await get_party_detail(
        session, business_id=business_id, party_id=party_id, role=role
    )
    await _append_party_audit(
        session,
        business_id=business_id,
        principal=principal,
        action_key=f"{role}.updated",
        party=party,
        before_state=before.model_dump(mode="json"),
        request_id=request_id,
    )
    return party


async def archive_party_role(
    session: AsyncSession,
    *,
    access: BusinessAccess,
    role: PartyRole,
    party_id: UUID,
    payload: PartyArchive,
    principal: Principal,
    request_id: str,
) -> PartyDetail:
    business_id = access.business.id
    before = await get_party_detail(
        session, business_id=business_id, party_id=party_id, role=role
    )
    if not before.can_edit:
        raise _imported_read_only()
    updated_party = await session.execute(
        text(
            """
            UPDATE amoeba.parties
            SET version = version + 1
            WHERE business_id = :business_id
              AND id = :party_id
              AND version = :expected_version
              AND source_metadata = '{}'::jsonb
              AND archived_at IS NULL
            """
        ),
        {
            "business_id": business_id,
            "party_id": party_id,
            "expected_version": payload.expected_version,
        },
    )
    if updated_party.rowcount != 1:
        raise _version_conflict()
    archived_role = await session.execute(
        text(
            """
            UPDATE amoeba.party_roles
            SET active = false
            WHERE business_id = :business_id
              AND party_id = :party_id
              AND role_key = :role_key
              AND active
            """
        ),
        {"business_id": business_id, "party_id": party_id, "role_key": role},
    )
    if archived_role.rowcount != 1:
        raise _not_found()
    party = await get_party_detail(
        session, business_id=business_id, party_id=party_id, role=None
    )
    await _append_party_audit(
        session,
        business_id=business_id,
        principal=principal,
        action_key=f"{role}.archived",
        party=party,
        before_state=before.model_dump(mode="json"),
        request_id=request_id,
    )
    return party
