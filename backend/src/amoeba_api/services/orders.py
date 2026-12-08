"""Transactional tenant-scoped sales-order operations."""

from dataclasses import dataclass
from decimal import DecimalException
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from pydantic import ValidationError

from amoeba_api.api.dependencies import BusinessAccess
from amoeba_api.auth.claims import Principal
from amoeba_api.core.errors import ApplicationError
from amoeba_api.schemas.commerce import DraftLineInput, ResolvedTaxPolicy
from amoeba_api.schemas.orders import (
    OrderArchive,
    OrderCreate,
    OrderDetail,
    OrderLine,
    OrderPatch,
    OrderSendTransition,
    OrderStatusHistory,
    OrderSummary,
    OrderTransition,
    LinkedInvoice,
    OrderCustomer,
)
from amoeba_api.services.audit import append_audit_event
from amoeba_api.services.calculations import MAX_NUMERIC_20_6, calculate_lines
from amoeba_api.services.document_numbers import allocate_document_number
from amoeba_api.services.idempotency import (
    IdempotencyDisposition,
    begin_idempotent_request,
    complete_idempotent_request,
)


@dataclass(frozen=True)
class OrderListPage:
    items: list[OrderSummary]
    has_more: bool


def _error(kind: str, title: str, detail: str, status_code: int = 409) -> ApplicationError:
    return ApplicationError(status_code=status_code, problem_type=kind, title=title, detail=detail)


def _not_found() -> ApplicationError:
    return _error("order-not-found", "Order not found", "The requested order is not available in this business.", 404)


def _read_only(kind: str = "order") -> ApplicationError:
    return _error(f"imported-{kind}-read-only", f"Imported {kind.title()} is read-only", f"Imported {kind}s are read-only and cannot be changed in UAT.")


def _draft_only() -> ApplicationError:
    return _error("order-not-draft", "Order is not editable", "Only unarchived draft orders can be changed in UAT.")


def _version_conflict() -> ApplicationError:
    return _error("order-version-conflict", "Order version conflict", "The order was changed by another request. Refresh and try again.")


ORDER_DETAIL_SQL = text(
    """
    SELECT o.*, p.display_name AS customer_name,
           o.source_metadata <> '{}'::jsonb AS is_imported
    FROM amoeba.orders AS o
    LEFT JOIN amoeba.parties AS p
      ON p.id = o.customer_id AND p.business_id = o.business_id
     AND p.archived_at IS NULL
    WHERE o.business_id = :business_id AND o.id = :order_id
      AND o.archived_at IS NULL
    FOR SHARE OF o
    """
)


async def _validated_customer(session: AsyncSession, *, business_id: UUID, customer_id: UUID) -> None:
    row = (await session.execute(text("""
        SELECT p.id FROM amoeba.parties AS p
        WHERE p.business_id = :business_id AND p.id = :customer_id
          AND p.status = 'active' AND p.archived_at IS NULL
          AND EXISTS (
              SELECT 1 FROM amoeba.party_roles AS role
              WHERE role.business_id = p.business_id AND role.party_id = p.id
                AND role.role_key = 'customer' AND role.active
          )
    """), {"business_id": business_id, "customer_id": customer_id})).scalar_one_or_none()
    if row is None:
        raise _error("customer-not-found", "Customer not found", "The customer must be active and have the customer role.", 422)


async def _resolve_tax_policies(
    session: AsyncSession, *, business_id: UUID, lines: list[DraftLineInput]
) -> dict[UUID, ResolvedTaxPolicy]:
    policies: dict[UUID, ResolvedTaxPolicy] = {}
    for tax_code_id in {line.tax_code_id for line in lines if line.tax_code_id is not None}:
        rows = (await session.execute(text("""
            SELECT rate.rate, rate.price_included
            FROM amoeba.tax_codes AS code
            JOIN amoeba.tax_rates AS rate
              ON rate.business_id = code.business_id AND rate.tax_code_id = code.id
            WHERE code.business_id = :business_id AND code.id = :tax_code_id
              AND code.active AND code.archived_at IS NULL
              AND rate.active AND rate.archived_at IS NULL
              AND (rate.effective_from IS NULL OR rate.effective_from <= CURRENT_DATE)
              AND (rate.effective_to IS NULL OR rate.effective_to >= CURRENT_DATE)
        """), {"business_id": business_id, "tax_code_id": tax_code_id})).mappings().all()
        if len(rows) != 1:
            raise _error("tax-policy-unresolved", "Tax policy is unresolved", "Each selected tax code must resolve to exactly one active effective policy.", 422)
        row = rows[0]
        if row["price_included"]:
            raise _error("tax-policy-inclusive", "Price-inclusive tax is unsupported", "Draft order lines require tax-exclusive policies.", 422)
        try:
            policy = ResolvedTaxPolicy(
                rate=row["rate"], price_included=False, applicability="applicable"
            )
            if not policy.rate.is_finite() or policy.rate > MAX_NUMERIC_20_6:
                raise ValueError("Tax rate is outside the supported range.")
        except (AttributeError, DecimalException, ValidationError, ValueError) as error:
            raise _error(
                "tax-policy-unresolved",
                "Tax policy is unresolved",
                "The effective tax policy has an invalid rate.",
                422,
            ) from error
        policies[tax_code_id] = policy
    return policies


async def _validate_products(session: AsyncSession, *, business_id: UUID, lines: list[DraftLineInput]) -> None:
    product_ids = {line.product_id for line in lines if line.product_id is not None}
    if not product_ids:
        return
    rows = (await session.execute(text("""
        SELECT id FROM amoeba.products
        WHERE business_id = :business_id AND id = ANY(:product_ids)
          AND status = 'active' AND sales_enabled AND archived_at IS NULL
    """), {"business_id": business_id, "product_ids": list(product_ids)})).scalars().all()
    if set(rows) != product_ids:
        raise _error("product-not-found", "Product not found", "Each catalog product must be active, sales-enabled, and belong to this business.", 422)


async def _calculate(session: AsyncSession, *, business_id: UUID, lines: list[DraftLineInput], currency: str):
    await _validate_products(session, business_id=business_id, lines=lines)
    tax_policies = await _resolve_tax_policies(session, business_id=business_id, lines=lines)
    try:
        return calculate_lines(lines, tax_policies, currency=currency)
    except ValueError as error:
        raise _error("invalid-order-lines", "Invalid order lines", str(error), 422) from error


_EDITABLE_STATUSES = {"draft"}
_SUBMITTABLE_STATUSES = {"draft"}
_SENDABLE_STATUSES = {"quote", "draft"}
_CONFIRMABLE_STATUSES = {"quote", "sent"}
_CANCELLABLE_STATUSES = {"draft", "quote", "sent"}


def _detail(row: dict[str, Any], *, can_write: bool, lines: list[OrderLine], history: list[OrderStatusHistory], invoices: list[LinkedInvoice]) -> OrderDetail:
    imported = row["is_imported"]
    status = row["status"]
    can_act = can_write and not imported
    return OrderDetail(
        id=row["id"], business_id=row["business_id"], order_number=row["order_number"],
        customer=OrderCustomer(id=row["customer_id"], display_name=row["customer_name"]) if row["customer_id"] is not None and row["customer_name"] is not None else None,
        status=status, currency=row["currency"], notes=row["notes"],
        quote_valid_until=row.get("quote_valid_until"),
        sent_at=row.get("sent_at"),
        confirmed_at=row.get("confirmed_at"),
        cancelled_at=row.get("cancelled_at"),
        subtotal=row["subtotal"],
        discount_total=row["discount_total"], tax_total=row["tax_total"], total=row["total"], version=row["version"],
        is_imported=imported,
        can_edit=can_act and status in _EDITABLE_STATUSES,
        can_submit_quote=can_act and status in _SUBMITTABLE_STATUSES,
        can_send=can_act and status in _SENDABLE_STATUSES,
        can_confirm=can_act and status in _CONFIRMABLE_STATUSES,
        can_cancel=can_act and status in _CANCELLABLE_STATUSES,
        lines=lines, status_history=history, linked_invoices=invoices,
    )


async def get_order_detail(session: AsyncSession, *, business_id: UUID, order_id: UUID, can_write: bool = True) -> OrderDetail:
    row = (await session.execute(ORDER_DETAIL_SQL, {"business_id": business_id, "order_id": order_id})).mappings().one_or_none()
    if row is None:
        raise _not_found()
    lines = [OrderLine.model_validate(dict(item)) for item in (await session.execute(text("""
        SELECT id, line_number, product_id, description, quantity, unit_price, discount_amount,
               tax_code_id, subtotal, tax_amount, total
        FROM amoeba.order_lines
        WHERE business_id = :business_id AND order_id = :order_id AND archived_at IS NULL
        ORDER BY line_number, id
    """), {"business_id": business_id, "order_id": order_id})).mappings().all()]
    history = [OrderStatusHistory.model_validate(dict(item)) for item in (await session.execute(text("""
        SELECT id, from_status, to_status, changed_at, reason
        FROM amoeba.order_status_history WHERE business_id = :business_id AND order_id = :order_id
        ORDER BY changed_at, id
    """), {"business_id": business_id, "order_id": order_id})).mappings().all()]
    invoices = [LinkedInvoice.model_validate(dict(item)) for item in (await session.execute(text("""
        SELECT id, invoice_number, status, total, currency FROM amoeba.invoices
        WHERE business_id = :business_id AND order_id = :order_id AND archived_at IS NULL
        ORDER BY created_at, id
    """), {"business_id": business_id, "order_id": order_id})).mappings().all()]
    return _detail(dict(row), can_write=can_write, lines=lines, history=history, invoices=invoices)


async def list_orders(
    session: AsyncSession,
    *,
    business_id: UUID,
    business_name: str,
    can_write: bool,
    after: tuple[datetime, UUID, UUID] | None,
    limit: int,
) -> OrderListPage:
    if not 1 <= limit <= 100:
        raise ValueError("Order list limit must be between 1 and 100.")
    rows = (await session.execute(text("""
        SELECT o.id, o.business_id, o.order_number, p.display_name AS customer_name,
               o.status, o.currency, o.total, o.version,
               o.source_metadata <> '{}'::jsonb AS is_imported,
               o.order_date, o.quote_valid_until,
               COALESCE(o.order_date, o.created_at) AS recency_at
        FROM amoeba.orders AS o LEFT JOIN amoeba.parties AS p
          ON p.business_id = o.business_id AND p.id = o.customer_id AND p.archived_at IS NULL
        WHERE o.business_id = :business_id AND o.archived_at IS NULL
          AND (
              CAST(:after_recency AS timestamptz) IS NULL
              OR (COALESCE(o.order_date, o.created_at), o.business_id, o.id) < (
                  CAST(:after_recency AS timestamptz),
                  CAST(:after_business_id AS uuid),
                  CAST(:after_order_id AS uuid)
              )
          )
        ORDER BY COALESCE(o.order_date, o.created_at) DESC, o.business_id DESC, o.id DESC
        LIMIT :fetch_limit
    """), {
        "business_id": business_id,
        "after_recency": after[0] if after is not None else None,
        "after_business_id": after[1] if after is not None else None,
        "after_order_id": after[2] if after is not None else None,
        "fetch_limit": limit + 1,
    })).mappings().all()
    items = [OrderSummary(
        **dict(row), business_name=business_name,
        can_edit=can_write and not row["is_imported"] and row["status"] == "draft",
    ) for row in rows]
    return OrderListPage(items=items[:limit], has_more=len(items) > limit)


async def _insert_lines(session: AsyncSession, *, business_id: UUID, order_id: UUID, calculated) -> None:
    for number, line in enumerate(calculated.lines, start=1):
        await session.execute(text("""
            INSERT INTO amoeba.order_lines (
                business_id, order_id, line_number, product_id, description, quantity,
                unit_price, discount_amount, subtotal, tax_amount, total, tax_code_id
            ) VALUES (
                :business_id, :order_id, :line_number, :product_id, :description, :quantity,
                :unit_price, :discount_amount, :subtotal, :tax_amount, :total, :tax_code_id
            )
        """), {"business_id": business_id, "order_id": order_id, "line_number": number, **line.model_dump()})


async def create_order(session: AsyncSession, *, access: BusinessAccess, payload: OrderCreate, idempotency_key: str, principal: Principal, request_id: str) -> tuple[int, dict]:
    business_id = access.business.id
    state = await begin_idempotent_request(session, business_id=business_id, scope="order.create", idempotency_key=idempotency_key, request_body=payload.model_dump(mode="json", exclude_none=True))
    if state.disposition is IdempotencyDisposition.REPLAY:
        return state.status_code or 201, state.response_body or {}
    if state.disposition is IdempotencyDisposition.IN_PROGRESS:
        raise _error("idempotency-in-progress", "Idempotency request is in progress", "An incomplete committed request requires explicit recovery.")
    await _validated_customer(session, business_id=business_id, customer_id=payload.customer_id)
    calculated = await _calculate(session, business_id=business_id, lines=payload.lines, currency=payload.currency)
    number = await allocate_document_number(session, business_id=business_id, sequence_key="orders", prefix="ORD-")
    order_id = (await session.execute(text("""
        INSERT INTO amoeba.orders (
            business_id, order_number, customer_id, status, order_date, currency, notes,
            subtotal, discount_total, tax_total, total
        ) VALUES (:business_id, :order_number, :customer_id, 'draft', now(), :currency, :notes,
                  :subtotal, :discount_total, :tax_total, :total)
        RETURNING id
    """), {"business_id": business_id, "order_number": number, "customer_id": payload.customer_id, "currency": calculated.currency, "notes": payload.notes, "subtotal": calculated.subtotal, "discount_total": calculated.discount_total, "tax_total": calculated.tax_total, "total": calculated.total})).scalar_one()
    await _insert_lines(session, business_id=business_id, order_id=order_id, calculated=calculated)
    await session.execute(text("""
        INSERT INTO amoeba.order_status_history (business_id, order_id, to_status, changed_by_user_id)
        VALUES (:business_id, :order_id, 'draft', :user_id)
    """), {"business_id": business_id, "order_id": order_id, "user_id": principal.profile_id})
    detail = await get_order_detail(session, business_id=business_id, order_id=order_id)
    body = {"data": detail.model_dump(mode="json")}
    await append_audit_event(session, business_id=business_id, principal=principal, action_key="order.created", resource_type="order", resource_id=order_id, before_state=None, after_state=body["data"], request_id=request_id)
    await complete_idempotent_request(session, state, status_code=201, response_body=body)
    return 201, body


async def _locked_order(session: AsyncSession, *, business_id: UUID, order_id: UUID) -> dict[str, Any]:
    row = (await session.execute(text("""
        SELECT *, source_metadata <> '{}'::jsonb AS is_imported
        FROM amoeba.orders WHERE business_id = :business_id AND id = :order_id
          AND archived_at IS NULL FOR UPDATE
    """), {"business_id": business_id, "order_id": order_id})).mappings().one_or_none()
    if row is None:
        raise _not_found()
    return dict(row)


async def update_order(session: AsyncSession, *, access: BusinessAccess, order_id: UUID, payload: OrderPatch, principal: Principal, request_id: str) -> OrderDetail:
    business_id = access.business.id
    current = await _locked_order(session, business_id=business_id, order_id=order_id)
    if current["is_imported"]:
        raise _read_only()
    if current["status"] != "draft":
        raise _draft_only()
    if current["version"] != payload.expected_version:
        raise _version_conflict()
    before_detail = await get_order_detail(
        session, business_id=business_id, order_id=order_id
    )
    customer_id = payload.customer_id or current["customer_id"]
    currency = payload.currency or current["currency"]
    lines = payload.lines
    notes = payload.notes if "notes" in payload.model_fields_set else current["notes"]
    if (
        lines is None
        and customer_id == current["customer_id"]
        and currency == current["currency"]
        and notes == current["notes"]
    ):
        raise _error(
            "order-no-change",
            "Order has no changes",
            "The requested patch does not change the order.",
            422,
        )
    await _validated_customer(session, business_id=business_id, customer_id=customer_id)
    calculated = await _calculate(session, business_id=business_id, lines=lines, currency=currency) if lines is not None else None
    result = await session.execute(text("""
        UPDATE amoeba.orders SET customer_id = :customer_id, currency = :currency,
          notes = :notes, subtotal = :subtotal, discount_total = :discount_total,
          tax_total = :tax_total, total = :total, version = version + 1
        WHERE business_id = :business_id AND id = :order_id AND version = :expected_version
    """), {"business_id": business_id, "order_id": order_id, "expected_version": payload.expected_version, "customer_id": customer_id, "currency": currency, "notes": notes, "subtotal": calculated.subtotal if calculated else current["subtotal"], "discount_total": calculated.discount_total if calculated else current["discount_total"], "tax_total": calculated.tax_total if calculated else current["tax_total"], "total": calculated.total if calculated else current["total"]})
    if result.rowcount != 1:
        raise _version_conflict()
    if calculated is not None:
        # Retire the old lines rather than DELETEing them: order_lines carries
        # an `archived_at` lifecycle and its uniqueness index is partial on
        # `archived_at IS NULL`, and amoeba_app is granted only
        # SELECT/INSERT/UPDATE on it (0019). A hard DELETE therefore failed with
        # `InsufficientPrivilegeError: permission denied for table order_lines`
        # and surfaced as a bare 500. This matches vendor_bills.py, which
        # already replaces its lines this way.
        await session.execute(text("""
            UPDATE amoeba.order_lines SET archived_at = now()
            WHERE business_id = :business_id AND order_id = :order_id
              AND archived_at IS NULL
        """), {"business_id": business_id, "order_id": order_id})
        await _insert_lines(session, business_id=business_id, order_id=order_id, calculated=calculated)
    detail = await get_order_detail(session, business_id=business_id, order_id=order_id)
    await append_audit_event(session, business_id=business_id, principal=principal, action_key="order.updated", resource_type="order", resource_id=order_id, before_state=before_detail.model_dump(mode="json"), after_state=detail.model_dump(mode="json"), request_id=request_id)
    return detail


async def _transition_order(
    session: AsyncSession,
    *,
    business_id: UUID,
    order_id: UUID,
    expected_version: int,
    from_statuses: set[str],
    to_status: str,
    extra_update: str = "",
    extra_params: dict | None = None,
) -> dict[str, Any]:
    current = await _locked_order(session, business_id=business_id, order_id=order_id)
    if current["is_imported"]:
        raise _read_only()
    if current["status"] not in from_statuses:
        raise _error(
            "order-invalid-transition",
            "Invalid order transition",
            f"Order must be in status {', '.join(sorted(from_statuses))} to perform this action.",
        )
    if current["version"] != expected_version:
        raise _version_conflict()
    params: dict = {"business_id": business_id, "order_id": order_id, "expected_version": expected_version, "to_status": to_status}
    if extra_params:
        params.update(extra_params)
    result = await session.execute(text(f"""
        UPDATE amoeba.orders SET status = :to_status, version = version + 1
        {extra_update}
        WHERE business_id = :business_id AND id = :order_id AND version = :expected_version
    """), params)
    if result.rowcount != 1:
        raise _version_conflict()
    return current


async def submit_quote(session: AsyncSession, *, access: BusinessAccess, order_id: UUID, payload: OrderTransition, principal: Principal, request_id: str) -> OrderDetail:
    business_id = access.business.id
    before = await get_order_detail(session, business_id=business_id, order_id=order_id)
    await _transition_order(session, business_id=business_id, order_id=order_id, expected_version=payload.expected_version, from_statuses={"draft"}, to_status="quote")
    await session.execute(text("""
        INSERT INTO amoeba.order_status_history (business_id, order_id, from_status, to_status, reason, changed_by_user_id)
        VALUES (:business_id, :order_id, 'draft', 'quote', :reason, :user_id)
    """), {"business_id": business_id, "order_id": order_id, "reason": payload.reason, "user_id": principal.profile_id})
    detail = await get_order_detail(session, business_id=business_id, order_id=order_id)
    await append_audit_event(session, business_id=business_id, principal=principal, action_key="order.submitted_quote", resource_type="order", resource_id=order_id, before_state=before.model_dump(mode="json"), after_state=detail.model_dump(mode="json"), request_id=request_id)
    return detail


async def send_order(session: AsyncSession, *, access: BusinessAccess, order_id: UUID, payload: OrderSendTransition, principal: Principal, request_id: str) -> OrderDetail:
    business_id = access.business.id
    before = await get_order_detail(session, business_id=business_id, order_id=order_id)
    from_status = before.status
    extra = ", sent_at = now()"
    extra_params: dict = {}
    if payload.quote_valid_until is not None:
        extra += ", quote_valid_until = :quote_valid_until"
        extra_params["quote_valid_until"] = payload.quote_valid_until
    await _transition_order(session, business_id=business_id, order_id=order_id, expected_version=payload.expected_version, from_statuses={"draft", "quote"}, to_status="sent", extra_update=extra, extra_params=extra_params)
    await session.execute(text("""
        INSERT INTO amoeba.order_status_history (business_id, order_id, from_status, to_status, changed_by_user_id)
        VALUES (:business_id, :order_id, :from_status, 'sent', :user_id)
    """), {"business_id": business_id, "order_id": order_id, "from_status": from_status, "user_id": principal.profile_id})
    detail = await get_order_detail(session, business_id=business_id, order_id=order_id)
    await append_audit_event(session, business_id=business_id, principal=principal, action_key="order.sent", resource_type="order", resource_id=order_id, before_state=before.model_dump(mode="json"), after_state=detail.model_dump(mode="json"), request_id=request_id)
    return detail


async def confirm_sale(session: AsyncSession, *, access: BusinessAccess, order_id: UUID, payload: OrderTransition, principal: Principal, request_id: str) -> OrderDetail:
    business_id = access.business.id
    before = await get_order_detail(session, business_id=business_id, order_id=order_id)
    from_status = before.status
    await _transition_order(session, business_id=business_id, order_id=order_id, expected_version=payload.expected_version, from_statuses={"quote", "sent"}, to_status="sale", extra_update=", confirmed_at = now()")
    await session.execute(text("""
        INSERT INTO amoeba.order_status_history (business_id, order_id, from_status, to_status, reason, changed_by_user_id)
        VALUES (:business_id, :order_id, :from_status, 'sale', :reason, :user_id)
    """), {"business_id": business_id, "order_id": order_id, "from_status": from_status, "reason": payload.reason, "user_id": principal.profile_id})
    detail = await get_order_detail(session, business_id=business_id, order_id=order_id)
    await append_audit_event(session, business_id=business_id, principal=principal, action_key="order.confirmed_sale", resource_type="order", resource_id=order_id, before_state=before.model_dump(mode="json"), after_state=detail.model_dump(mode="json"), request_id=request_id)
    return detail


async def cancel_order(session: AsyncSession, *, access: BusinessAccess, order_id: UUID, payload: OrderTransition, principal: Principal, request_id: str) -> OrderDetail:
    business_id = access.business.id
    before = await get_order_detail(session, business_id=business_id, order_id=order_id)
    from_status = before.status
    await _transition_order(session, business_id=business_id, order_id=order_id, expected_version=payload.expected_version, from_statuses={"draft", "quote", "sent"}, to_status="cancel", extra_update=", cancelled_at = now()")
    await session.execute(text("""
        INSERT INTO amoeba.order_status_history (business_id, order_id, from_status, to_status, reason, changed_by_user_id)
        VALUES (:business_id, :order_id, :from_status, 'cancel', :reason, :user_id)
    """), {"business_id": business_id, "order_id": order_id, "from_status": from_status, "reason": payload.reason, "user_id": principal.profile_id})
    detail = await get_order_detail(session, business_id=business_id, order_id=order_id)
    await append_audit_event(session, business_id=business_id, principal=principal, action_key="order.cancelled", resource_type="order", resource_id=order_id, before_state=before.model_dump(mode="json"), after_state=detail.model_dump(mode="json"), request_id=request_id)
    return detail


async def archive_order(session: AsyncSession, *, access: BusinessAccess, order_id: UUID, payload: OrderArchive, principal: Principal, request_id: str) -> OrderDetail:
    business_id = access.business.id
    current = await _locked_order(session, business_id=business_id, order_id=order_id)
    if current["is_imported"]:
        raise _read_only()
    if current["status"] != "draft":
        raise _draft_only()
    if current["version"] != payload.expected_version:
        raise _version_conflict()
    before_detail = await get_order_detail(
        session, business_id=business_id, order_id=order_id
    )
    await session.execute(text("""
        UPDATE amoeba.orders SET archived_at = now(), version = version + 1
        WHERE business_id = :business_id AND id = :order_id AND version = :expected_version
    """), {"business_id": business_id, "order_id": order_id, "expected_version": payload.expected_version})
    archived = before_detail.model_copy(
        update={"version": current["version"] + 1, "can_edit": False}
    )
    await append_audit_event(session, business_id=business_id, principal=principal, action_key="order.archived", resource_type="order", resource_id=order_id, before_state=before_detail.model_dump(mode="json"), after_state=archived.model_dump(mode="json"), request_id=request_id)
    return archived
