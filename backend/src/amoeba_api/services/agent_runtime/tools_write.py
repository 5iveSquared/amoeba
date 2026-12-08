"""The connector's write tools: the bookkeeping a person does with a click.

Each one is the route's service call and nothing else. The input is checked by
the route's own request model, the service gets the person's own access and
principal, and the permission is the route's own `require_permission` key —
so a write through Claude passes exactly the checks the same click in Amoeba
would, and fails with the same words. Nothing here posts, voids or matches by
any other path.

They are `medium`: they change the books, so the runner refuses them to any
agent without a grant at that level, but they do not wait for an approval.
What leaves the business — email, money — is `high` and stays out of the
connector (`direct.MAX_EXPOSED_RISK`).

Retrying is safe where it matters. Bills and invoices carry `expected_version`,
so a second payment or void sent with the same version is refused rather than
recorded twice; a statement re-import skips what is already on file.

`request_id` on the service's audit event is `mcp:<run id>`, which is how an
audit row says the person did this through the connector rather than in the
app, and points at the run that recorded the call.
"""

from __future__ import annotations

import copy
import hashlib
import json
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ValidationError
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from amoeba_api.core.errors import ApplicationError
from amoeba_api.services.agent_runtime import store
from amoeba_api.services.agent_runtime.registry import Actor, ToolSpec, register


def _model_schema(
    model: type[BaseModel],
    *,
    ids: dict[str, str] | None = None,
    extra: dict[str, dict] | None = None,
) -> dict:
    """The tool's JSON Schema: `ids` (path parameters) plus the request model.

    Pydantic's schema refers to nested models through `$defs`; the model only
    reads what is inline, so references are expanded in place.
    """
    raw = model.model_json_schema()
    defs = raw.get("$defs", {})

    def inline(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return inline(copy.deepcopy(defs[node["$ref"].rsplit("/", 1)[-1]]))
            return {key: inline(value) for key, value in node.items() if key != "title"}
        if isinstance(node, list):
            return [inline(item) for item in node]
        return node

    body = inline({key: value for key, value in raw.items() if key != "$defs"})
    id_properties = {
        name: {"type": "string", "format": "uuid", "description": description}
        for name, description in (ids or {}).items()
    }
    return {
        "type": "object",
        "properties": {**id_properties, **body.get("properties", {}), **(extra or {})},
        "required": [*id_properties, *body.get("required", [])],
        "additionalProperties": False,
    }


def _parse(model: type[BaseModel], payload: dict[str, Any]) -> Any:
    """The request model, or a 422 a person can read."""
    try:
        return model.model_validate(payload)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"]) or "input"
        raise ApplicationError(
            status_code=422,
            problem_type="invalid-tool-input",
            title="Invalid input",
            detail=f"{where}: {first['msg']}",
        ) from None


def _uuid(value: str, field: str) -> UUID:
    try:
        return UUID(str(value))
    except ValueError:
        raise ApplicationError(
            status_code=422,
            problem_type="invalid-tool-input",
            title="Invalid id",
            detail=f"{field} must be an id as returned by another tool.",
        ) from None


def _person(actor: Actor) -> tuple[Any, Any]:
    """The access and principal a write runs as. Writes are never an agent's own."""
    if actor.principal is None or actor.access is None or actor.access.membership_id is None:
        raise ApplicationError(
            status_code=403,
            problem_type="person-required",
            title="Needs a person",
            detail="This changes the books, so it only runs on behalf of a person.",
        )
    return actor.access, actor.principal


def _spelled_out(exc: ApplicationError) -> ApplicationError:
    """A refusal whose reasons are in `errors` says them in `detail` too.

    The runner hands Claude `detail` only, and some services put the useful
    part — "Email is required for vendors." — in `errors` behind a generic
    "One or more request values are invalid."
    """
    messages = [error.get("message") for error in exc.errors or [] if error.get("message")]
    if messages:
        exc.detail = " ".join(messages)
    return exc


def _request_id(actor: Actor) -> str:
    return f"mcp:{actor.agent_run_id}"


def _out(value: Any) -> dict:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    return store.jsonable(value)


# ── Bank accounts and statements ──────────────────────────────────────────────


async def _bank_accounts_list(
    session: AsyncSession, *, business_id: UUID, actor: Actor, include_archived: bool = False
) -> dict:
    from amoeba_api.api.v1.endpoints.accounting import BankAccount
    from amoeba_api.services.reconciliation import list_bank_accounts

    accounts = await list_bank_accounts(
        session, business_id=business_id, include_archived=include_archived
    )
    return {"bank_accounts": [_out(BankAccount.model_validate(row)) for row in accounts]}


async def _bank_statement_import(
    session: AsyncSession,
    *,
    business_id: UUID,
    actor: Actor,
    bank_account_id: str,
    preview: bool = False,
    **payload: Any,
) -> dict:
    from amoeba_api.api.v1.endpoints.accounting import StatementImport, StatementImportResult
    from amoeba_api.services.reconciliation import import_statement_rows

    _person(actor)
    parsed = _parse(StatementImport, payload)
    account_id = _uuid(bank_account_id, "bank_account_id")

    async def run() -> dict:
        result = await import_statement_rows(
            session,
            business_id=business_id,
            bank_account_id=account_id,
            rows=[row.model_dump() for row in parsed.rows],
            force=parsed.force,
        )
        return _out(StatementImportResult.model_validate(result))

    if not preview:
        return {**await run(), "preview": False}
    # The real import, inside a savepoint that is always rolled back: the
    # preview is exactly what importing would do, duplicates and all, and
    # leaves no row and no queued task behind.
    savepoint = await session.begin_nested()
    try:
        result = await run()
    finally:
        await savepoint.rollback()
    return {**result, "preview": True, "note": "Preview only. Nothing was imported."}


# ── Reconciliation ────────────────────────────────────────────────────────────


def _view(view: dict) -> dict:
    from amoeba_api.api.v1.endpoints.accounting import ReconciliationView

    return _out(ReconciliationView.model_validate(view))


async def _reconciliation_start(
    session: AsyncSession, *, business_id: UUID, actor: Actor, bank_account_id: str, **payload: Any
) -> dict:
    from amoeba_api.api.v1.endpoints.accounting import ReconciliationCreate
    from amoeba_api.services.reconciliation import create_reconciliation

    _person(actor)
    parsed = _parse(ReconciliationCreate, payload)
    return _view(await create_reconciliation(
        session,
        business_id=business_id,
        bank_account_id=_uuid(bank_account_id, "bank_account_id"),
        statement_starts_on=parsed.statement_starts_on,
        statement_ends_on=parsed.statement_ends_on,
        statement_opening_balance=parsed.statement_opening_balance,
        statement_closing_balance=parsed.statement_closing_balance,
    ))


async def _reconciliation_auto_match(
    session: AsyncSession, *, business_id: UUID, actor: Actor, reconciliation_id: str, **payload: Any
) -> dict:
    from amoeba_api.api.v1.endpoints.accounting import (
        AutoMatchResult,
        ReconciliationAutoMatchRequest,
    )
    from amoeba_api.services.reconciliation import auto_match_reconciliation

    _person(actor)
    parsed = _parse(ReconciliationAutoMatchRequest, payload)
    result = await auto_match_reconciliation(
        session,
        business_id=business_id,
        reconciliation_id=_uuid(reconciliation_id, "reconciliation_id"),
        window_days=parsed.window_days,
    )
    return _out(AutoMatchResult.model_validate(result))


async def _reconciliation_match(
    session: AsyncSession, *, business_id: UUID, actor: Actor, reconciliation_id: str, **payload: Any
) -> dict:
    from amoeba_api.api.v1.endpoints.accounting import ReconciliationMatchRequest
    from amoeba_api.services.reconciliation import match_reconciliation_item

    _person(actor)
    parsed = _parse(ReconciliationMatchRequest, payload)
    return _view(await match_reconciliation_item(
        session,
        business_id=business_id,
        reconciliation_id=_uuid(reconciliation_id, "reconciliation_id"),
        bank_transaction_id=parsed.bank_transaction_id,
        journal_line_id=parsed.journal_line_id,
    ))


async def _reconciliation_unmatch(
    session: AsyncSession, *, business_id: UUID, actor: Actor, reconciliation_id: str, **payload: Any
) -> dict:
    from amoeba_api.api.v1.endpoints.accounting import ReconciliationUnmatchRequest
    from amoeba_api.services.reconciliation import unmatch_reconciliation_item

    _person(actor)
    parsed = _parse(ReconciliationUnmatchRequest, payload)
    return _view(await unmatch_reconciliation_item(
        session,
        business_id=business_id,
        reconciliation_id=_uuid(reconciliation_id, "reconciliation_id"),
        item_id=parsed.item_id,
    ))


async def _reconciliation_close(
    session: AsyncSession, *, business_id: UUID, actor: Actor, reconciliation_id: str
) -> dict:
    from amoeba_api.services.reconciliation import close_reconciliation

    _access, principal = _person(actor)
    return _view(await close_reconciliation(
        session,
        business_id=business_id,
        reconciliation_id=_uuid(reconciliation_id, "reconciliation_id"),
        user_id=principal.profile_id,
    ))


async def _reconciliation_update_balances(
    session: AsyncSession, *, business_id: UUID, actor: Actor, reconciliation_id: str, **payload: Any
) -> dict:
    from amoeba_api.api.v1.endpoints.accounting import StatementBalancesUpdate
    from amoeba_api.services.reconciliation import update_statement_balances

    _access, principal = _person(actor)
    parsed = _parse(StatementBalancesUpdate, payload)
    return _view(await update_statement_balances(
        session,
        business_id=business_id,
        reconciliation_id=_uuid(reconciliation_id, "reconciliation_id"),
        principal=principal,
        request_id=_request_id(actor),
        statement_opening_balance=parsed.statement_opening_balance,
        statement_closing_balance=parsed.statement_closing_balance,
        reason=parsed.reason,
    ))


async def _bank_transactions_exclude(
    session: AsyncSession, *, business_id: UUID, actor: Actor, bank_transaction_id: str, **payload: Any
) -> dict:
    from amoeba_api.api.v1.endpoints.accounting import (
        BankTransactionExclude,
        BankTransactionExclusion,
    )
    from amoeba_api.services.reconciliation import exclude_bank_transaction

    _access, principal = _person(actor)
    parsed = _parse(BankTransactionExclude, payload)
    return _out(BankTransactionExclusion.model_validate(await exclude_bank_transaction(
        session,
        business_id=business_id,
        bank_transaction_id=_uuid(bank_transaction_id, "bank_transaction_id"),
        principal=principal,
        request_id=_request_id(actor),
        reason=parsed.reason,
    )))


async def _bank_transactions_restore(
    session: AsyncSession, *, business_id: UUID, actor: Actor, bank_transaction_id: str
) -> dict:
    from amoeba_api.api.v1.endpoints.accounting import BankTransactionExclusion
    from amoeba_api.services.reconciliation import restore_bank_transaction

    _access, principal = _person(actor)
    return _out(BankTransactionExclusion.model_validate(await restore_bank_transaction(
        session,
        business_id=business_id,
        bank_transaction_id=_uuid(bank_transaction_id, "bank_transaction_id"),
        principal=principal,
        request_id=_request_id(actor),
    )))


# ── Briefing ──────────────────────────────────────────────────────────────────


async def _briefing_dismiss(
    session: AsyncSession, *, business_id: UUID, actor: Actor, item_id: str
) -> dict:
    from datetime import UTC, datetime

    from amoeba_api.core.config import get_settings
    from amoeba_api.services import briefing

    access, principal = _person(actor)
    return await briefing.dismiss(
        session,
        access=access,
        principal=principal,
        settings=get_settings(),
        target_id=item_id,
        now=datetime.now(UTC),
    )


# ── Vendors ───────────────────────────────────────────────────────────────────


async def _vendors_list(
    session: AsyncSession,
    *,
    business_id: UUID,
    actor: Actor,
    search: str | None = None,
    limit: int = 50,
) -> dict:
    from amoeba_api.services.parties import list_parties

    page = await list_parties(
        session,
        business_id=business_id,
        role="vendor",
        search=search or None,
        can_write=False,
        limit=max(1, min(int(limit), 100)),
    )
    return {"vendors": [_out(item) for item in page.items], "has_more": page.has_more}


async def _vendors_create(
    session: AsyncSession, *, business_id: UUID, actor: Actor, **payload: Any
) -> dict:
    from amoeba_api.schemas.parties import PartyCreate
    from amoeba_api.services.parties import create_party

    access, principal = _person(actor)
    parsed = _parse(PartyCreate, payload)
    # Keyed on what is being created, so the same vendor sent twice — a retry,
    # or Claude asking again — returns the first one instead of a duplicate.
    body = json.dumps(parsed.model_dump(mode="json", exclude_none=True), sort_keys=True)
    key = "mcp-vendor:" + hashlib.sha256(body.encode("utf-8")).hexdigest()[:40]
    try:
        _status, response = await create_party(
            session,
            access=access,
            role="vendor",
            payload=parsed,
            idempotency_key=key,
            principal=principal,
            request_id=_request_id(actor),
        )
    except ApplicationError as exc:
        raise _spelled_out(exc) from None
    return _out(response.get("data", response))


async def _vendors_update(
    session: AsyncSession, *, business_id: UUID, actor: Actor, vendor_id: str, **payload: Any
) -> dict:
    from amoeba_api.schemas.parties import PartyPatch
    from amoeba_api.services.parties import update_party

    access, principal = _person(actor)
    try:
        detail = await update_party(
            session,
            access=access,
            role="vendor",
            party_id=_uuid(vendor_id, "vendor_id"),
            payload=_parse(PartyPatch, payload),
            principal=principal,
            request_id=_request_id(actor),
        )
    except ApplicationError as exc:
        raise _spelled_out(exc) from None
    return _out(detail)


# ── Scheduled jobs ────────────────────────────────────────────────────────────

#: How long a connector-driven job session waits for a row lock before giving
#: up (`_scheduled_jobs_run`).
_JOB_LOCK_TIMEOUT = "30s"


class _LockTimeoutSession(Session):
    """A session whose every transaction starts with `SET LOCAL lock_timeout`.

    Per transaction, because `SET LOCAL` ends with one and the jobs commit
    many times (business by business, reminder by reminder).
    """


@event.listens_for(_LockTimeoutSession, "after_begin")
def _set_lock_timeout(_session, _transaction, connection) -> None:  # noqa: ANN001
    connection.exec_driver_sql(f"SET LOCAL lock_timeout = '{_JOB_LOCK_TIMEOUT}'")



async def _scheduled_jobs_set_enabled(
    session: AsyncSession,
    *,
    business_id: UUID,
    actor: Actor,
    job_key: str,
    enabled: bool,
    expected_version: int,
) -> dict:
    """The Automations screen's switch, audited as the screen's is."""
    from amoeba_api.services import scheduled_job_settings

    _, principal = _person(actor)
    if (
        not isinstance(enabled, bool)
        or isinstance(expected_version, bool)
        or not isinstance(expected_version, int)
        or expected_version < 0
    ):
        raise ApplicationError(
            status_code=422,
            problem_type="invalid-tool-input",
            title="Invalid input",
            detail="enabled must be true or false and expected_version a whole number from 0.",
        )
    try:
        setting = await scheduled_job_settings.switch(
            session,
            business_id=business_id,
            principal=principal,
            job_key=job_key,
            enabled=enabled,
            expected_version=expected_version,
            request_id=_request_id(actor),
        )
    except ApplicationError as exc:
        raise _spelled_out(exc) from None
    return _out({
        "job_key": setting.job_key,
        "enabled": setting.enabled,
        "version": setting.version,
        "changed_at": setting.changed_at,
    })


async def _scheduled_jobs_run(
    session: AsyncSession,
    *,
    business_id: UUID,
    actor: Actor,
    job_key: str,
    confirm: bool = False,
    preview_token: str | None = None,
) -> dict:
    """Run one job now, on sessions of its own (`scheduled_job_settings.run_now`).

    The caller's transaction is still open while the run goes on — the
    connector commits after the tool returns — so a job session that wants a
    lock that transaction holds would wait on it forever, and it on the job.
    Every job session therefore gives up on a lock after `_JOB_LOCK_TIMEOUT`
    and the run fails with an error instead of hanging.

    In-house agents must not be granted `scheduled_jobs.run` until the run
    moves out of the caller's transaction: an agent's transaction holds more
    than a person's connector call does, and a timeout is a mitigation, not a
    fix.
    """
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from amoeba_api.core.config import get_settings
    from amoeba_api.services import scheduled_job_settings

    _, principal = _person(actor)
    if not isinstance(confirm, bool) or (
        preview_token is not None and not isinstance(preview_token, str)
    ):
        raise ApplicationError(
            status_code=422,
            problem_type="invalid-tool-input",
            title="Invalid input",
            detail="confirm must be true or false, and preview_token a string.",
        )
    try:
        outcome = await scheduled_job_settings.run_now(
            job_key=job_key,
            actor_id=principal.profile_id,
            # The job opens its own sessions on the engine this call runs on.
            session_factory=async_sessionmaker(
                session.bind,
                expire_on_commit=False,
                sync_session_class=_LockTimeoutSession,
            ),
            settings=get_settings(),
            confirm=confirm,
            preview_token=preview_token,
        )
    except ApplicationError as exc:
        raise _spelled_out(exc) from None
    return _out(outcome)


# ── Entries and accounts written by hand ──────────────────────────────────────


def _payload_key(prefix: str, model: BaseModel, **ids: Any) -> str:
    """Keyed on what is being written, so a retry returns the first result."""
    body = json.dumps(
        {**model.model_dump(mode="json", exclude_none=True), **{k: str(v) for k, v in ids.items()}},
        sort_keys=True,
    )
    return f"mcp-{prefix}:" + hashlib.sha256(body.encode("utf-8")).hexdigest()[:40]


def _entry(entry: dict) -> dict:
    from amoeba_api.api.v1.endpoints.accounting import JournalEntryDetail

    return _out(JournalEntryDetail.model_validate(entry))


async def _ledger_accounts_list(session: AsyncSession, *, business_id: UUID, actor: Actor) -> dict:
    from amoeba_api.services.journal_entries import list_ledger_accounts

    return {"accounts": [_out(row) for row in await list_ledger_accounts(session, business_id=business_id)]}


async def _ledger_accounts_create(
    session: AsyncSession, *, business_id: UUID, actor: Actor, **payload: Any
) -> dict:
    from amoeba_api.schemas.journal_entries import LedgerAccountCreate
    from amoeba_api.services.journal_entries import create_ledger_account

    access, principal = _person(actor)
    parsed = _parse(LedgerAccountCreate, payload)
    return _out(await create_ledger_account(
        session,
        access=access,
        payload=parsed,
        principal=principal,
        request_id=_request_id(actor),
        idempotency_key=_payload_key("ledger-account", parsed),
    ))


async def _ledger_accounts_update(
    session: AsyncSession, *, business_id: UUID, actor: Actor, account_id: str, **payload: Any
) -> dict:
    from amoeba_api.schemas.journal_entries import LedgerAccountPatch
    from amoeba_api.services.journal_entries import update_ledger_account

    access, principal = _person(actor)
    return _out(await update_ledger_account(
        session,
        access=access,
        account_id=_uuid(account_id, "account_id"),
        payload=_parse(LedgerAccountPatch, payload),
        principal=principal,
        request_id=_request_id(actor),
    ))


async def _journal_entries_create(
    session: AsyncSession, *, business_id: UUID, actor: Actor, **payload: Any
) -> dict:
    from amoeba_api.schemas.journal_entries import ManualJournalEntryCreate
    from amoeba_api.services.journal_entries import create_manual_entry

    access, principal = _person(actor)
    parsed = _parse(ManualJournalEntryCreate, payload)
    return _entry(await create_manual_entry(
        session,
        access=access,
        payload=parsed,
        principal=principal,
        request_id=_request_id(actor),
        idempotency_key=_payload_key("journal-entry", parsed),
    ))


async def _journal_entries_reverse(
    session: AsyncSession, *, business_id: UUID, actor: Actor, entry_id: str, **payload: Any
) -> dict:
    from amoeba_api.schemas.journal_entries import JournalEntryReversal
    from amoeba_api.services.journal_entries import reverse_entry

    access, principal = _person(actor)
    return _entry(await reverse_entry(
        session,
        access=access,
        entry_id=_uuid(entry_id, "entry_id"),
        payload=_parse(JournalEntryReversal, payload),
        principal=principal,
        request_id=_request_id(actor),
    ))


async def _bank_transactions_categorize(
    session: AsyncSession, *, business_id: UUID, actor: Actor, bank_transaction_id: str, **payload: Any
) -> dict:
    from amoeba_api.schemas.journal_entries import BankTransactionCategorize
    from amoeba_api.services.journal_entries import categorize_bank_transaction

    access, principal = _person(actor)
    result = await categorize_bank_transaction(
        session,
        access=access,
        bank_transaction_id=_uuid(bank_transaction_id, "bank_transaction_id"),
        payload=_parse(BankTransactionCategorize, payload),
        principal=principal,
        request_id=_request_id(actor),
    )
    return {"entry": _entry(result["entry"]), "matched_in": result["matched_in"]}


# ── Bills and invoices ────────────────────────────────────────────────────────


def _document_tool(
    *,
    service: Any,
    model: type[BaseModel] | None,
    id_field: str | None,
) -> Any:
    """A handler for one bill or invoice service call.

    Every bill and invoice service takes the same keywords — access, payload,
    principal, request_id, and the document's id when there is one — so the
    handlers differ only in which service, which model and which id.
    """

    async def handler(session: AsyncSession, *, business_id: UUID, actor: Actor, **tool_input: Any) -> dict:
        access, principal = _person(actor)
        kwargs: dict[str, Any] = {}
        if id_field is not None:
            kwargs[id_field] = _uuid(tool_input.pop(id_field), id_field)
        if model is not None:
            kwargs["payload"] = _parse(model, tool_input)
        detail = await service()(
            session,
            access=access,
            principal=principal,
            request_id=_request_id(actor),
            **kwargs,
        )
        return _out(detail)

    return handler


def _bills(name: str) -> Any:
    def load() -> Any:
        from amoeba_api.services import vendor_bills

        return getattr(vendor_bills, name)

    return load


def _invoices(name: str) -> Any:
    def load() -> Any:
        from amoeba_api.services import invoices

        return getattr(invoices, name)

    return load


def _write_specs() -> tuple[ToolSpec, ...]:
    from amoeba_api.api.v1.endpoints.accounting import (
        BankTransactionExclude,
        ReconciliationAutoMatchRequest,
        ReconciliationCreate,
        ReconciliationMatchRequest,
        ReconciliationUnmatchRequest,
        StatementBalancesUpdate,
        StatementImport,
    )
    from amoeba_api.schemas.journal_entries import (
        BankTransactionCategorize,
        JournalEntryReversal,
        LedgerAccountCreate,
        LedgerAccountPatch,
        ManualJournalEntryCreate,
    )
    from amoeba_api.schemas.parties import PartyCreate, PartyPatch
    from amoeba_api.schemas.invoices import (
        InvoiceCreate,
        InvoicePatch,
        InvoicePaymentRecord,
        InvoiceTransition,
    )
    from amoeba_api.schemas.vendor_bills import (
        VendorBillCreate,
        VendorBillPatch,
        VendorBillPayment,
        VendorBillPaymentReversal,
        VendorBillReversal,
        VendorBillTransition,
    )

    account = {"bank_account_id": "The bank account, from bank_accounts_list."}
    reconciliation = {"reconciliation_id": "The reconciliation, from reconciliation_start."}
    bank_line = {
        "bank_transaction_id": (
            "The statement line, from bank_transactions_recent or reconciliation_get."
        ),
    }
    bill = {"bill_id": "The bill, from bills_list or bills_get."}
    invoice = {"invoice_id": "The invoice, from invoices_list_open."}
    version_note = (
        " expected_version is the document's current version from the last read; "
        "a stale one is refused, so a retry can never record anything twice."
    )

    return (
        ToolSpec(
            key="bank.accounts_list",
            name="Bank accounts",
            description=(
                "The business's bank accounts with their ids, currency and how many "
                "statement lines each holds. Use the id for statement imports, "
                "reconciliations and payments."
            ),
            risk="low",
            input_schema={
                "type": "object",
                "properties": {"include_archived": {"type": "boolean"}},
                "required": [],
                "additionalProperties": False,
            },
            handler=_bank_accounts_list,
        ),
        ToolSpec(
            key="bank.statement_import",
            name="Import bank statement",
            description=(
                "Import bank statement lines into one bank account. Read the statement "
                "file yourself and send its lines as rows: transaction_date (YYYY-MM-DD), "
                "amount (negative for money out, as a decimal string), description, and "
                "the bank's own transaction id as external_id when it has one. Lines "
                "already on file are skipped and reported; lines with the same day and "
                "amount as one on file are held back as possible duplicates unless force "
                "is true. Set preview to true to see exactly what would import without "
                "importing anything. Changes the books immediately when preview is false."
            ),
            risk="medium",
            input_schema=_model_schema(
                StatementImport,
                ids=account,
                extra={"preview": {"type": "boolean", "description": "Report only; import nothing."}},
            ),
            handler=_bank_statement_import,
            permission_key="accounting.write",
            resource_type="bank_account",
            resource_id_field="bank_account_id",
        ),
        ToolSpec(
            key="reconciliation.start",
            name="Start a reconciliation",
            description=(
                "Open a draft reconciliation of one bank account against one statement "
                "period, with the statement's opening and closing balances."
            ),
            risk="medium",
            input_schema=_model_schema(ReconciliationCreate, ids=account),
            handler=_reconciliation_start,
            permission_key="accounting.write",
            resource_type="bank_account",
            resource_id_field="bank_account_id",
        ),
        ToolSpec(
            key="reconciliation.auto_match",
            name="Auto-match a reconciliation",
            description=(
                "Match statement lines to book lines where the match is unambiguous "
                "(same amount, within window_days), and report what was left for a person."
            ),
            risk="medium",
            input_schema=_model_schema(ReconciliationAutoMatchRequest, ids=reconciliation),
            handler=_reconciliation_auto_match,
            permission_key="accounting.write",
            resource_type="reconciliation",
            resource_id_field="reconciliation_id",
        ),
        ToolSpec(
            key="reconciliation.match",
            name="Match reconciliation lines",
            description=(
                "Match one statement line to one book line by hand. Either side may be "
                "left out for a one-sided item, but not both."
            ),
            risk="medium",
            input_schema=_model_schema(ReconciliationMatchRequest, ids=reconciliation),
            handler=_reconciliation_match,
            permission_key="accounting.write",
            resource_type="reconciliation",
            resource_id_field="reconciliation_id",
        ),
        ToolSpec(
            key="reconciliation.unmatch",
            name="Unmatch reconciliation lines",
            description="Undo one match, returning both sides to the unmatched columns.",
            risk="medium",
            input_schema=_model_schema(ReconciliationUnmatchRequest, ids=reconciliation),
            handler=_reconciliation_unmatch,
            permission_key="accounting.write",
            resource_type="reconciliation",
            resource_id_field="reconciliation_id",
            destructive=True,
        ),
        ToolSpec(
            key="reconciliation.update_balances",
            name="Correct statement balances",
            description=(
                "Correct the statement opening or closing balance of an open "
                "reconciliation, for a figure typed in wrong or taken from the "
                "wrong statement. Give the reason; it goes in the audit log."
            ),
            risk="medium",
            input_schema=_model_schema(StatementBalancesUpdate, ids=reconciliation),
            handler=_reconciliation_update_balances,
            permission_key="accounting.write",
            resource_type="reconciliation",
            resource_id_field="reconciliation_id",
        ),
        ToolSpec(
            key="bank.transactions_exclude",
            name="Exclude a statement line",
            description=(
                "Take one statement line off the statement because it does not belong "
                "there, such as a line imported twice. Give the reason. Refused while "
                "the line is matched in a reconciliation: unmatch it first. The line is "
                "kept (a re-import still skips it) and can be put back with "
                "bank_transactions_restore. Confirm with the user which line is the "
                "duplicate before calling this."
            ),
            risk="medium",
            input_schema=_model_schema(BankTransactionExclude, ids=bank_line),
            handler=_bank_transactions_exclude,
            permission_key="accounting.write",
            resource_type="bank_transaction",
            resource_id_field="bank_transaction_id",
            destructive=True,
        ),
        ToolSpec(
            key="bank.transactions_restore",
            name="Restore an excluded statement line",
            description="Put a statement line that was excluded back on the statement.",
            risk="medium",
            input_schema={
                "type": "object",
                "properties": {
                    "bank_transaction_id": {
                        "type": "string", "format": "uuid",
                        "description": bank_line["bank_transaction_id"],
                    },
                },
                "required": ["bank_transaction_id"],
                "additionalProperties": False,
            },
            handler=_bank_transactions_restore,
            permission_key="accounting.write",
            resource_type="bank_transaction",
            resource_id_field="bank_transaction_id",
        ),
        ToolSpec(
            key="reconciliation.close",
            name="Close a reconciliation",
            description=(
                "Close a reconciliation, attesting that statement and books agree. "
                "Refused while any difference remains."
            ),
            risk="medium",
            input_schema={
                "type": "object",
                "properties": {
                    "reconciliation_id": {
                        "type": "string", "format": "uuid",
                        "description": reconciliation["reconciliation_id"],
                    },
                },
                "required": ["reconciliation_id"],
                "additionalProperties": False,
            },
            handler=_reconciliation_close,
            permission_key="accounting.write",
            resource_type="reconciliation",
            resource_id_field="reconciliation_id",
        ),
        ToolSpec(
            key="briefing.dismiss",
            name="Dismiss a briefing alert",
            description=(
                "Stop showing the signed-in person one line from briefing_get's "
                "needs_you, by its id. It comes back by itself if what it says "
                "changes (another bill overdue, a new amount). Hides only: it does not "
                "pay, void or fix anything, so prefer fixing the cause when there is one."
            ),
            risk="medium",
            input_schema={
                "type": "object",
                "properties": {
                    "item_id": {"type": "string", "description": "The id of a needs_you line."},
                },
                "required": ["item_id"],
                "additionalProperties": False,
            },
            handler=_briefing_dismiss,
        ),
        ToolSpec(
            key="vendors.list",
            name="Vendors",
            description=(
                "The business's vendors with their ids, optionally filtered by name. "
                "Check here before vendors_create so a vendor is not added twice; "
                "bills_create takes the id as vendor_id."
            ),
            risk="low",
            input_schema={
                "type": "object",
                "properties": {
                    "search": {"type": "string", "description": "Part of the vendor's name."},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                },
                "required": [],
                "additionalProperties": False,
            },
            handler=_vendors_list,
        ),
        ToolSpec(
            key="vendors.create",
            name="Create a vendor",
            description=(
                "Add a vendor. party_type is organization or person; email is required "
                "for vendors. Sending the same vendor again returns the one already "
                "created rather than a duplicate. Check vendors_list first."
            ),
            risk="medium",
            input_schema=_model_schema(PartyCreate),
            handler=_vendors_create,
            permission_key="vendors.write",
            resource_type="party",
        ),
        ToolSpec(
            key="vendors.update",
            name="Edit a vendor",
            description=(
                "Change a vendor's name, email, phone, website, notes or address. The "
                "email cannot be cleared." + version_note
            ),
            risk="medium",
            input_schema=_model_schema(PartyPatch, ids={"vendor_id": "The vendor, from vendors_list."}),
            handler=_vendors_update,
            permission_key="vendors.write",
            resource_type="party",
            resource_id_field="vendor_id",
        ),
        ToolSpec(
            key="ledger.accounts_list",
            name="Chart of accounts",
            description=(
                "The business's active ledger accounts with id, code, name, type and "
                "version. manual_entries_allowed says whether journal_entries_create and "
                "bank_transactions_categorize may use it (receivables and payables may not)."
            ),
            risk="low",
            input_schema={"type": "object", "properties": {}, "required": [], "additionalProperties": False},
            handler=_ledger_accounts_list,
        ),
        ToolSpec(
            key="ledger.accounts_create",
            name="Add a ledger account",
            description=(
                "Add an account to the chart of accounts, e.g. a loan liability "
                "(liability_non_current) or a second income account (income). account_code "
                "is optional and follows the highest code of the same type when left out. "
                "Banks, receivables and payables can't be added here. Check "
                "ledger_accounts_list first; sending the same account again returns the first."
            ),
            risk="medium",
            input_schema=_model_schema(LedgerAccountCreate),
            handler=_ledger_accounts_create,
            permission_key="accounting.write",
            resource_type="ledger_account",
        ),
        ToolSpec(
            key="ledger.accounts_update",
            name="Rename a ledger account",
            description=(
                "Change an account's name or code. Its type can't change." + version_note
            ),
            risk="medium",
            input_schema=_model_schema(
                LedgerAccountPatch, ids={"account_id": "The account, from ledger_accounts_list."}
            ),
            handler=_ledger_accounts_update,
            permission_key="accounting.write",
            resource_type="ledger_account",
            resource_id_field="account_id",
        ),
        ToolSpec(
            key="journal_entries.create",
            name="Post a journal entry",
            description=(
                "Post a balanced journal entry immediately, in the business's base "
                "currency. Each line is a debit or a credit on one account; debits must "
                "equal credits exactly. No lines on receivables or payables: use bills and "
                "invoices for those. For a bank statement line, use "
                "bank_transactions_categorize instead. Sending the same entry again "
                "returns the first one, so two genuinely identical entries need different "
                "references."
            ),
            risk="medium",
            input_schema=_model_schema(ManualJournalEntryCreate),
            handler=_journal_entries_create,
            permission_key="accounting.write",
            resource_type="journal_entry",
        ),
        ToolSpec(
            key="journal_entries.reverse",
            name="Reverse a journal entry",
            description=(
                "Undo a journal entry posted with journal_entries_create or "
                "bank_transactions_categorize by posting its mirror image, dated "
                "reversal_date or today. Entries written by bills, invoices or their "
                "payments are refused: reverse those on the document. Unmatch a "
                "reconciled entry first. Returns the reversal."
            ),
            risk="medium",
            input_schema=_model_schema(
                JournalEntryReversal, ids={"entry_id": "The journal entry to undo."}
            ),
            handler=_journal_entries_reverse,
            permission_key="accounting.write",
            resource_type="journal_entry",
            resource_id_field="entry_id",
            destructive=True,
        ),
        ToolSpec(
            key="bank.transactions_categorize",
            name="Categorize a bank line",
            description=(
                "Book one unmatched bank statement line against an account (what the "
                "money was for, or where it came from), using the line's own date, "
                "amount and description. Also matches it in the bank account's open "
                "reconciliation when one covers the date, and says which in matched_in. "
                "Prefer this to journal_entries_create for anything on a statement. "
                "Find lines with bank_transactions_recent unmatched_only."
            ),
            risk="medium",
            input_schema=_model_schema(
                BankTransactionCategorize,
                ids={"bank_transaction_id": "The statement line, from bank_transactions_recent."},
            ),
            handler=_bank_transactions_categorize,
            permission_key="accounting.write",
            resource_type="bank_transaction",
            resource_id_field="bank_transaction_id",
        ),
        ToolSpec(
            key="bills.create",
            name="Create a bill",
            description=(
                "Draft a vendor bill with its lines. The server computes tax and totals. "
                "A draft is not in the books until bills_post."
            ),
            risk="medium",
            input_schema=_model_schema(VendorBillCreate),
            handler=_document_tool(service=_bills("create_bill"), model=VendorBillCreate, id_field=None),
            permission_key="vendor_bills.write",
            resource_type="vendor_bill",
        ),
        ToolSpec(
            key="bills.update",
            name="Edit a draft bill",
            description="Change a draft bill. Only drafts can be edited." + version_note,
            risk="medium",
            input_schema=_model_schema(VendorBillPatch, ids=bill),
            handler=_document_tool(service=_bills("update_bill"), model=VendorBillPatch, id_field="bill_id"),
            permission_key="vendor_bills.write",
            resource_type="vendor_bill",
            resource_id_field="bill_id",
        ),
        ToolSpec(
            key="bills.post",
            name="Post a bill",
            description="Post a draft bill to the books." + version_note,
            risk="medium",
            input_schema=_model_schema(VendorBillTransition, ids=bill),
            handler=_document_tool(service=_bills("post_bill"), model=VendorBillTransition, id_field="bill_id"),
            permission_key="vendor_bills.write",
            resource_type="vendor_bill",
            resource_id_field="bill_id",
        ),
        ToolSpec(
            key="bills.record_payment",
            name="Record a bill payment",
            description=(
                "Record that a posted bill was paid: amount, payment_date, and the "
                "bank_account_id (from bank_accounts_list) the money left — the payment "
                "is booked to that bank's ledger account, so it can match the bank's "
                "statement line. This updates the books only; it does not pay anyone. "
                "Refused for more than the amount due. A payment recorded wrongly is "
                "undone with bills_reverse_payment." + version_note
            ),
            risk="medium",
            # Required here though optional on the route: without it the payment
            # falls back to the first cash account, which for a business with a
            # real bank is the wrong one, and silently so.
            input_schema={
                **_model_schema(VendorBillPayment, ids=bill),
                "required": [*_model_schema(VendorBillPayment, ids=bill)["required"], "bank_account_id"],
            },
            handler=_document_tool(
                service=_bills("record_bill_payment"), model=VendorBillPayment, id_field="bill_id"
            ),
            permission_key="vendor_bills.write",
            resource_type="vendor_bill",
            resource_id_field="bill_id",
        ),
        ToolSpec(
            key="bills.reverse_payment",
            name="Reverse a bill payment",
            description=(
                "Undo one payment recorded on a bill — wrong bank, date or amount — by "
                "posting its exact mirror image dated reversal_date (today when left "
                "out). The bill reopens for that amount and can then be paid again "
                "correctly. payment_id comes from the payments list in bills_get. Needs "
                "a reason. Moves no money." + version_note
            ),
            risk="medium",
            input_schema=_model_schema(VendorBillPaymentReversal, ids=bill),
            handler=_document_tool(
                service=_bills("reverse_bill_payment"), model=VendorBillPaymentReversal, id_field="bill_id"
            ),
            permission_key="vendor_bills.write",
            resource_type="vendor_bill",
            resource_id_field="bill_id",
            destructive=True,
        ),
        ToolSpec(
            key="bills.void",
            name="Void a bill",
            description=(
                "Void a bill entered by mistake or twice, writing a reversing entry dated "
                "reversal_date (today when left out). Only unpaid bills can be voided: "
                "reverse its payments first with bills_reverse_payment." + version_note
            ),
            risk="medium",
            input_schema=_model_schema(VendorBillReversal, ids=bill),
            handler=_document_tool(service=_bills("void_bill"), model=VendorBillReversal, id_field="bill_id"),
            permission_key="vendor_bills.write",
            resource_type="vendor_bill",
            resource_id_field="bill_id",
            destructive=True,
        ),
        ToolSpec(
            key="invoices.create",
            name="Create an invoice",
            description=(
                "Draft an invoice, either from a confirmed order (order_id) or standalone "
                "(customer_id, currency and lines). Not sent and not in the books until "
                "invoices_post; this connector never emails it."
            ),
            risk="medium",
            input_schema=_model_schema(InvoiceCreate),
            handler=_document_tool(service=_invoices("create_invoice"), model=InvoiceCreate, id_field=None),
            permission_key="invoices.write",
            resource_type="invoice",
        ),
        ToolSpec(
            key="invoices.update",
            name="Edit a draft invoice",
            description="Change a draft invoice's dates or notes." + version_note,
            risk="medium",
            input_schema=_model_schema(InvoicePatch, ids=invoice),
            handler=_document_tool(service=_invoices("update_invoice"), model=InvoicePatch, id_field="invoice_id"),
            permission_key="invoices.write",
            resource_type="invoice",
            resource_id_field="invoice_id",
        ),
        ToolSpec(
            key="invoices.post",
            name="Post an invoice",
            description="Post a draft invoice to the books. Does not email it." + version_note,
            risk="medium",
            input_schema=_model_schema(InvoiceTransition, ids=invoice),
            handler=_document_tool(service=_invoices("post_invoice"), model=InvoiceTransition, id_field="invoice_id"),
            permission_key="invoices.write",
            resource_type="invoice",
            resource_id_field="invoice_id",
        ),
        ToolSpec(
            key="invoices.record_payment",
            name="Record an invoice payment",
            description=(
                "Record that a customer paid a posted invoice. Updates the books only; "
                "it does not charge anyone." + version_note
            ),
            risk="medium",
            input_schema=_model_schema(InvoicePaymentRecord, ids=invoice),
            handler=_document_tool(
                service=_invoices("record_invoice_payment"), model=InvoicePaymentRecord, id_field="invoice_id"
            ),
            permission_key="invoices.write",
            resource_type="invoice",
            resource_id_field="invoice_id",
        ),
        ToolSpec(
            key="invoices.void",
            name="Void an invoice",
            description="Void an invoice issued by mistake, with a reason." + version_note,
            risk="medium",
            input_schema=_model_schema(InvoiceTransition, ids=invoice),
            handler=_document_tool(service=_invoices("void_invoice"), model=InvoiceTransition, id_field="invoice_id"),
            permission_key="invoices.write",
            resource_type="invoice",
            resource_id_field="invoice_id",
            destructive=True,
        ),
        ToolSpec(
            key="scheduled_jobs.set_enabled",
            name="Switch a scheduled job on or off",
            description=(
                "Switch one of Amoeba's scheduled jobs on or off for the whole install, "
                "as the Automations screen's switch does. job_key and expected_version "
                "come from scheduled_jobs_list (version 0 means never switched). A job "
                "that is off is skipped on its next run; a run already in progress "
                "finishes. Needs the deployment.configure permission."
            ),
            risk="medium",
            input_schema={
                "type": "object",
                "properties": {
                    "job_key": {"type": "string", "description": "The job's key, from scheduled_jobs_list."},
                    "enabled": {"type": "boolean"},
                    "expected_version": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "The version scheduled_jobs_list returned for this job.",
                    },
                },
                "required": ["job_key", "enabled", "expected_version"],
                "additionalProperties": False,
            },
            handler=_scheduled_jobs_set_enabled,
            permission_key="deployment.configure",
            resource_type="scheduled_job",
            resource_id_field="job_key",
        ),
        ToolSpec(
            key="scheduled_jobs.run",
            name="Run a scheduled job now",
            description=(
                "Run one scheduled job now and answer with what it did. Refused while the "
                "job is switched off or already running. For gmail_send_reminders, which "
                "emails customers about overdue invoices, call once without confirm: it "
                "sends nothing and returns would_send (who would be emailed, by which "
                "business and from which mailbox) and a preview_token. The preview works "
                "even while the job is switched off. Show the user that list, and only "
                "after they say yes call again with confirm: true and the preview_token "
                "from the preview; then it returns sent. If the due reminders changed "
                "since the preview it sends nothing and says so: preview again. Other "
                "jobs run at once. Needs the deployment.configure permission."
            ),
            risk="medium",
            input_schema={
                "type": "object",
                "properties": {
                    "job_key": {"type": "string", "description": "The job's key, from scheduled_jobs_list."},
                    "confirm": {
                        "type": "boolean",
                        "description": "Only gmail_send_reminders reads this. Leave out to preview.",
                    },
                    "preview_token": {
                        "type": "string",
                        "description": (
                            "Required with confirm: the preview_token the preview returned."
                        ),
                    },
                },
                "required": ["job_key"],
                "additionalProperties": False,
            },
            handler=_scheduled_jobs_run,
            permission_key="deployment.configure",
            resource_type="scheduled_job",
            resource_id_field="job_key",
        ),
    )


WRITE_TOOLS = _write_specs()

for _spec in WRITE_TOOLS:
    register(_spec)
