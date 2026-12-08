"""Accounting and financial report routes."""

import logging
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

import anthropic
from fastapi import APIRouter, Depends, File, Header, Query, Request, UploadFile, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import (
    BusinessAccess,
    get_tenant_business_access,
    require_permission,
)
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.errors import ApplicationError, problem_responses
from amoeba_api.db.dependencies import get_session
from amoeba_api.schemas.common import DataResponse
from amoeba_api.schemas.journal_entries import (
    BankTransactionCategorize,
    JournalEntryReversal,
    LedgerAccountCreate,
    LedgerAccountPatch,
    ManualJournalEntryCreate,
)
from amoeba_api.services import deployment_settings
from amoeba_api.services.accounting_agent import list_proposals, propose_matches
from amoeba_api.services.agent_runtime.recording import AgentUnavailable, recorded_run
from amoeba_api.services.reconciliation import (
    # Private only by name: extraction must reject a missing or archived
    # account exactly as import does, and duplicating that would let the two
    # drift apart.
    _get_bank_account,
    candidate_book_lines,
    archive_bank_account,
    auto_match_reconciliation,
    close_reconciliation,
    create_bank_account,
    create_reconciliation,
    exclude_bank_transaction,
    import_statement_rows,
    list_bank_accounts,
    list_bank_transactions,
    list_reconciliations,
    match_reconciliation_item,
    reconciliation_status,
    reconciliation_view,
    reopen_reconciliation,
    restore_bank_transaction,
    unmatch_reconciliation_item,
    update_statement_balances,
)
from amoeba_api.services.statement_pdf import (
    StatementExtractionError,
    extract_statement,
)
from amoeba_api.services.journal_entries import (
    categorize_bank_transaction,
    create_ledger_account,
    create_manual_entry,
    entry_detail,
    reverse_entry,
    update_ledger_account,
)
from amoeba_api.services.journals import (
    general_ledger,
    list_journal_entries,
)
from amoeba_api.services.accounting_types import (
    INCOME_TYPES,
    PROFIT_LOSS_TYPES,
    account_type_values,
)

logger = logging.getLogger(__name__)

router = APIRouter()

_INCOME_TYPE_VALUES = frozenset(account_type_values(INCOME_TYPES))


class LedgerAccount(BaseModel):
    id: UUID
    account_code: str
    name: str
    account_type: str
    normal_balance: str
    parent_account_id: UUID | None = None
    active: bool
    #: For a rename's `expected_version`. Absent from the chart-of-accounts read.
    version: int | None = None


class TrialBalanceLine(BaseModel):
    account_code: str
    account_name: str
    account_type: str
    normal_balance: str
    debit_total: Decimal
    credit_total: Decimal
    balance: Decimal


class TrialBalanceReport(BaseModel):
    business_id: UUID
    as_of: date
    currency: str
    lines: list[TrialBalanceLine]
    total_debits: Decimal
    total_credits: Decimal
    #: False means a broken journal entry exists — see the ERROR log.
    is_balanced: bool
    #: `total_debits - total_credits`; zero when the ledger is sound.
    difference: Decimal


class PnLLine(BaseModel):
    account_code: str
    account_name: str
    account_type: str
    amount: Decimal


class PnLSection(BaseModel):
    label: str
    lines: list[PnLLine]
    total: Decimal


class PnLReport(BaseModel):
    business_id: UUID
    date_from: date
    date_to: date
    currency: str
    income: PnLSection
    expenses: PnLSection
    net_profit: Decimal


@router.get(
    "/businesses/{business_id}/accounting/chart-of-accounts",
    response_model=DataResponse[list[LedgerAccount]],
    response_model_exclude_none=True,
    responses=problem_responses([404]),
    tags=["accounting"],
)
async def get_chart_of_accounts(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
    active_only: Annotated[bool, Query()] = True,
) -> DataResponse[list[LedgerAccount]]:
    rows = (await session.execute(text("""
        SELECT id, account_code, name, account_type, normal_balance, parent_account_id, active
        FROM amoeba.ledger_accounts
        WHERE business_id = :business_id
          AND (:active_only = false OR active = true)
          AND archived_at IS NULL
        ORDER BY account_code
    """), {"business_id": access.business.id, "active_only": active_only})).mappings().all()
    return DataResponse(data=[LedgerAccount.model_validate(dict(r)) for r in rows])


@router.get(
    "/businesses/{business_id}/accounting/trial-balance",
    response_model=DataResponse[TrialBalanceReport],
    response_model_exclude_none=True,
    responses=problem_responses([404]),
    tags=["accounting"],
)
async def get_trial_balance(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
    as_of: Annotated[date | None, Query()] = None,
    currency: Annotated[str | None, Query(pattern=r"^[A-Z]{3}$")] = None,
    include_zero_balance: Annotated[bool, Query()] = False,
) -> DataResponse[TrialBalanceReport]:
    business_id = access.business.id
    report_date = as_of or date.today()
    report_currency = currency or access.business.base_currency

    # The posting filters must live in a subquery, not in a LEFT JOIN ON clause.
    # In the ON clause they only null out the `je` columns and leave the `jl`
    # rows in the aggregate, so draft, cancelled, reversed and future-dated
    # entries all counted toward the balance.
    #
    # Only entries denominated in `report_currency` are included; Amoeba does
    # not convert foreign-currency entries yet, so summing them would produce
    # a meaningless total.
    rows = (await session.execute(text("""
        SELECT
            la.account_code,
            la.name AS account_name,
            la.account_type,
            la.normal_balance,
            COALESCE(agg.debit_total, 0) AS debit_total,
            COALESCE(agg.credit_total, 0) AS credit_total,
            CASE la.normal_balance
                WHEN 'debit'  THEN COALESCE(agg.debit_total, 0) - COALESCE(agg.credit_total, 0)
                WHEN 'credit' THEN COALESCE(agg.credit_total, 0) - COALESCE(agg.debit_total, 0)
            END AS balance
        FROM amoeba.ledger_accounts la
        LEFT JOIN (
            SELECT jl.ledger_account_id,
                   jl.business_id,
                   SUM(jl.debit) AS debit_total,
                   SUM(jl.credit) AS credit_total
            FROM amoeba.journal_lines jl
            JOIN amoeba.journal_entries je
              ON je.id = jl.journal_entry_id
             AND je.business_id = jl.business_id
             AND je.status = 'posted'
             AND je.entry_date <= :as_of
             AND je.currency = :currency
            WHERE jl.business_id = :business_id
            GROUP BY jl.ledger_account_id, jl.business_id
        ) agg
          ON agg.ledger_account_id = la.id
         AND agg.business_id = la.business_id
        WHERE la.business_id = :business_id
          AND la.archived_at IS NULL
          -- Inactive accounts stay out of the report unless they carry posted
          -- activity; dropping those rows would make a sound ledger look
          -- unbalanced.
          AND (la.active = true OR agg.ledger_account_id IS NOT NULL)
          AND (
                :include_zero_balance = true
                OR COALESCE(agg.debit_total, 0) <> 0
                OR COALESCE(agg.credit_total, 0) <> 0
          )
        ORDER BY la.account_code
    """), {
        "business_id": business_id,
        "as_of": report_date,
        "currency": report_currency,
        "include_zero_balance": include_zero_balance,
    })).mappings().all()

    lines = [TrialBalanceLine.model_validate(dict(r)) for r in rows]
    total_debits = sum((line.debit_total for line in lines), Decimal("0"))
    total_credits = sum((line.credit_total for line in lines), Decimal("0"))
    difference = total_debits - total_credits
    is_balanced = difference == 0

    if not is_balanced:
        logger.error(
            "Trial balance does not balance for business %s as of %s in %s: "
            "debits %s, credits %s, difference %s. A journal entry is broken.",
            business_id,
            report_date,
            report_currency,
            total_debits,
            total_credits,
            difference,
        )

    return DataResponse(data=TrialBalanceReport(
        business_id=business_id,
        as_of=report_date,
        currency=report_currency,
        lines=lines,
        total_debits=total_debits,
        total_credits=total_credits,
        is_balanced=is_balanced,
        difference=difference,
    ))


@router.get(
    "/businesses/{business_id}/accounting/profit-loss",
    response_model=DataResponse[PnLReport],
    response_model_exclude_none=True,
    responses=problem_responses([404]),
    tags=["accounting"],
)
async def get_profit_loss(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
    date_from: Annotated[date | None, Query()] = None,
    date_to: Annotated[date | None, Query()] = None,
    currency: Annotated[str | None, Query(pattern=r"^[A-Z]{3}$")] = None,
) -> DataResponse[PnLReport]:
    business_id = access.business.id
    today = date.today()
    from_date = date_from or date(today.year, 1, 1)
    to_date = date_to or today
    report_currency = currency or access.business.base_currency

    rows = (await session.execute(text("""
        SELECT
            la.account_code,
            la.name AS account_name,
            la.account_type,
            la.normal_balance,
            COALESCE(SUM(jl.credit), 0) - COALESCE(SUM(jl.debit), 0) AS net_credit,
            COALESCE(SUM(jl.debit), 0) - COALESCE(SUM(jl.credit), 0) AS net_debit
        FROM amoeba.ledger_accounts la
        JOIN amoeba.journal_lines jl ON jl.ledger_account_id = la.id AND jl.business_id = la.business_id
        JOIN amoeba.journal_entries je ON je.id = jl.journal_entry_id AND je.business_id = la.business_id
          AND je.status = 'posted'
          AND je.entry_date BETWEEN :date_from AND :date_to
          AND je.currency = :currency
        WHERE la.business_id = :business_id
          AND la.account_type = ANY(:account_types)
          AND la.archived_at IS NULL
        GROUP BY la.id, la.account_code, la.name, la.account_type, la.normal_balance
        ORDER BY la.account_code
    """), {
        "business_id": business_id,
        "date_from": from_date,
        "date_to": to_date,
        "currency": report_currency,
        "account_types": account_type_values(PROFIT_LOSS_TYPES),
    })).mappings().all()

    income_lines: list[PnLLine] = []
    expense_lines: list[PnLLine] = []
    for r in rows:
        if r["account_type"] in _INCOME_TYPE_VALUES:
            income_lines.append(PnLLine(
                account_code=r["account_code"], account_name=r["account_name"],
                account_type=r["account_type"], amount=Decimal(str(r["net_credit"])),
            ))
        else:
            expense_lines.append(PnLLine(
                account_code=r["account_code"], account_name=r["account_name"],
                account_type=r["account_type"], amount=Decimal(str(r["net_debit"])),
            ))

    income_total = sum((line.amount for line in income_lines), Decimal("0"))
    expense_total = sum((line.amount for line in expense_lines), Decimal("0"))
    net_profit = income_total - expense_total

    return DataResponse(data=PnLReport(
        business_id=business_id, date_from=from_date, date_to=to_date, currency=report_currency,
        income=PnLSection(label="Income", lines=income_lines, total=income_total),
        expenses=PnLSection(label="Expenses", lines=expense_lines, total=expense_total),
        net_profit=net_profit,
    ))


# ---------------------------------------------------------------------------
# The journal, and one account's activity
# ---------------------------------------------------------------------------


class JournalEntrySummary(BaseModel):
    id: UUID
    entry_number: str
    entry_date: date
    status: str
    description: str | None = None
    currency: str
    source_type: str | None = None
    source_id: UUID | None = None
    reversal_of_entry_id: UUID | None = None
    journal_code: str | None = None
    journal_name: str | None = None
    total_debit: Decimal
    total_credit: Decimal
    line_count: int
    posted_at: datetime | None = None
    created_at: datetime


class JournalEntryLine(BaseModel):
    id: UUID
    line_number: int
    description: str | None = None
    debit: Decimal
    credit: Decimal
    ledger_account_id: UUID | None = None
    account_code: str | None = None
    account_name: str | None = None
    account_type: str | None = None
    party_id: UUID | None = None
    party_name: str | None = None


class JournalEntryDetail(JournalEntrySummary):
    line_count: int = 0
    lines: list[JournalEntryLine]
    #: The entry that undoes this one, when there is one.
    reversed_by_entry_id: UUID | None = None


class GeneralLedgerLine(BaseModel):
    id: UUID
    journal_entry_id: UUID
    entry_number: str
    entry_date: date
    entry_description: str | None = None
    description: str | None = None
    source_type: str | None = None
    journal_code: str | None = None
    party_name: str | None = None
    debit: Decimal
    credit: Decimal
    #: The account's balance after this line, in the direction it runs.
    running_balance: Decimal


class GeneralLedger(BaseModel):
    account_id: UUID
    account_code: str
    account_name: str
    account_type: str
    normal_balance: str
    date_from: date | None = None
    date_to: date | None = None
    #: Everything before `date_from`, so a filtered window still ties out.
    opening_balance: Decimal
    closing_balance: Decimal
    total_debit: Decimal
    total_credit: Decimal
    lines: list[GeneralLedgerLine]


@router.get(
    "/businesses/{business_id}/accounting/journal-entries",
    response_model=DataResponse[list[JournalEntrySummary]],
    response_model_exclude_none=True,
    tags=["accounting"],
)
async def get_journal_entries(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
    date_from: date | None = None,
    date_to: date | None = None,
    journal_id: UUID | None = None,
    source_type: str | None = None,
    account_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> DataResponse[list[JournalEntrySummary]]:
    """Every posted entry, newest first, with its totals already summed."""
    entries = await list_journal_entries(
        session,
        business_id=access.business.id,
        date_from=date_from,
        date_to=date_to,
        journal_id=journal_id,
        source_type=source_type,
        account_id=account_id,
        limit=limit,
    )
    return DataResponse(data=[JournalEntrySummary.model_validate(e) for e in entries])


@router.get(
    "/businesses/{business_id}/accounting/journal-entries/{entry_id}",
    response_model=DataResponse[JournalEntryDetail],
    response_model_exclude_none=True,
    responses=problem_responses([404]),
    tags=["accounting"],
)
async def get_journal_entry_detail(
    entry_id: UUID,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[JournalEntryDetail]:
    entry = await entry_detail(session, business_id=access.business.id, entry_id=entry_id)
    return DataResponse(data=JournalEntryDetail.model_validate(entry))


@router.get(
    "/businesses/{business_id}/accounting/general-ledger",
    response_model=DataResponse[GeneralLedger],
    response_model_exclude_none=True,
    responses=problem_responses([404]),
    tags=["accounting"],
)
async def get_general_ledger(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
    account_id: UUID,
    date_from: date | None = None,
    date_to: date | None = None,
) -> DataResponse[GeneralLedger]:
    """One account's activity in date order, with a running balance."""
    ledger = await general_ledger(
        session,
        business_id=access.business.id,
        account_id=account_id,
        date_from=date_from,
        date_to=date_to,
    )
    return DataResponse(data=GeneralLedger.model_validate(ledger))


# ---------------------------------------------------------------------------
# Bank reconciliation — where each account stands
# ---------------------------------------------------------------------------


class ReconciliationStatus(BaseModel):
    bank_account_id: UUID
    account_name: str
    bank_name: str | None = None
    currency: str
    ledger_account_id: UUID | None = None
    ledger_account_code: str | None = None
    ledger_account_name: str | None = None
    book_lines: int
    matched_book_lines: int
    unmatched_book_lines: int
    ledger_balance: Decimal
    statement_lines: int
    statement_total: Decimal
    statement_earliest: date | None = None
    statement_latest: date | None = None
    #: What somebody has to explain. The point of the whole report.
    difference: Decimal
    #: False when no statement has ever been imported — which is not the same
    #: as an account that reconciles.
    has_statement_data: bool
    ties: bool


@router.get(
    "/businesses/{business_id}/accounting/reconciliation-status",
    response_model=DataResponse[list[ReconciliationStatus]],
    response_model_exclude_none=True,
    tags=["accounting"],
)
async def get_reconciliation_status(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[list[ReconciliationStatus]]:
    """Which bank accounts agree with their statements, and by how much they don't.

    Read-only: this reports on the books, it does not change them.
    """
    report = await reconciliation_status(session, business_id=access.business.id)
    return DataResponse(data=[ReconciliationStatus.model_validate(row) for row in report])


class BankAccount(BaseModel):
    id: UUID
    account_name: str
    bank_name: str | None = None
    masked_account_number: str | None = None
    currency: str
    status: str
    ledger_account_id: UUID | None = None
    ledger_account_code: str | None = None
    ledger_account_name: str | None = None
    transaction_count: int = 0
    created_at: datetime


class BankAccountCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_name: str = Field(min_length=1)
    currency: str = Field(min_length=3, max_length=3)
    #: The ledger account this bank account reconciles against. Getting this
    #: wrong means reconciling against the wrong balance permanently.
    ledger_account_id: UUID
    bank_name: str | None = None
    masked_account_number: str | None = None


class StatementRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    transaction_date: date
    amount: Decimal
    description: str | None = None
    counterparty_name: str | None = None
    #: The bank's own identifier where it supplies one. Trusted over the
    #: content fingerprint, because the bank knows what is one transaction.
    external_id: str | None = None


class StatementImport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rows: list[StatementRow]
    #: Import rows that look like duplicates anyway. Two identical payments on
    #: one day are legitimate and only a person can tell.
    force: bool = False


class StatementImportResult(BaseModel):
    imported: int
    #: Already on file, matched exactly. Re-importing an overlapping range
    #: is normal, so these are skipped and reported, not treated as errors.
    duplicates: list[dict]
    #: Same day and same amount as something already on file, worded
    #: differently — what the same transaction looks like when it arrives
    #: from a second source. Held back for a person, because two identical
    #: amounts on one day are also perfectly real.
    possible_duplicates: list[dict] = []


class ExtractedStatementRow(BaseModel):
    """A row read off a PDF. Not yet imported — nothing is written until the
    person confirms these and posts them to the ordinary import route."""

    transaction_date: date
    amount: Decimal
    description: str | None = None
    external_id: str | None = None


class RejectedStatementRow(BaseModel):
    """A row that could not be read, reported rather than dropped.

    A statement that imports short and says nothing is worse than one that
    refuses, because the books look complete."""

    reason: str
    raw: dict[str, str | None]


class StatementExtractionResult(BaseModel):
    rows: list[ExtractedStatementRow]
    rejected: list[RejectedStatementRow]
    #: The statement's own brought-forward and carried-forward balances, when it
    #: prints them. They are what makes the reading checkable.
    opening_balance: Decimal | None = None
    closing_balance: Decimal | None = None
    rows_total: Decimal
    #: `closing - (opening + rows_total)`. Zero means no row was lost, gained, or
    #: given the wrong sign. Null means the statement printed no balances to
    #: check against, so the reading is unverified and the person must eyeball it.
    control_total_difference: Decimal | None = None
    balances: bool
    period_start: date | None = None
    period_end: date | None = None
    account_hint: str | None = None
    model: str


class BankTransaction(BaseModel):
    id: UUID
    external_id: str | None = None
    transaction_date: date
    description: str | None = None
    amount: Decimal
    currency: str
    status: str
    counterparty_name: str | None = None
    journal_entry_id: UUID | None = None
    entry_number: str | None = None
    #: The reconciliation that has cleared this line, if any.
    matched_in: str | None = None
    created_at: datetime


@router.get(
    "/businesses/{business_id}/accounting/bank-accounts",
    response_model=DataResponse[list[BankAccount]],
    response_model_exclude_none=True,
    tags=["accounting"],
)
async def get_bank_accounts(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
    include_archived: bool = False,
) -> DataResponse[list[BankAccount]]:
    accounts = await list_bank_accounts(
        session, business_id=access.business.id, include_archived=include_archived
    )
    return DataResponse(data=[BankAccount.model_validate(a) for a in accounts])


@router.post(
    "/businesses/{business_id}/accounting/bank-accounts",
    response_model=DataResponse[BankAccount],
    response_model_exclude_none=True,
    status_code=status.HTTP_201_CREATED,
    responses=problem_responses([404, 409, 422]),
    tags=["accounting"],
)
async def post_bank_account(
    payload: BankAccountCreate,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[BankAccount]:
    await require_permission(access, "accounting.write", session, request.app.state.settings)
    account = await create_bank_account(
        session,
        business_id=access.business.id,
        account_name=payload.account_name,
        currency=payload.currency,
        ledger_account_id=payload.ledger_account_id,
        bank_name=payload.bank_name,
        masked_account_number=payload.masked_account_number,
    )
    await session.commit()
    return DataResponse(data=BankAccount.model_validate(account))


@router.post(
    "/businesses/{business_id}/accounting/bank-accounts/{bank_account_id}/archive",
    response_model=DataResponse[BankAccount],
    response_model_exclude_none=True,
    responses=problem_responses([404]),
    tags=["accounting"],
)
async def post_archive_bank_account(
    bank_account_id: UUID,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[BankAccount]:
    """Archive an account, freeing its ledger account for a correct mapping."""
    await require_permission(access, "accounting.write", session, request.app.state.settings)
    account = await archive_bank_account(
        session, business_id=access.business.id, bank_account_id=bank_account_id
    )
    await session.commit()
    return DataResponse(data=BankAccount.model_validate(account))


@router.post(
    "/businesses/{business_id}/accounting/bank-accounts/{bank_account_id}/statement-import",
    response_model=DataResponse[StatementImportResult],
    responses=problem_responses([404, 422]),
    tags=["accounting"],
)
async def post_statement_import(
    bank_account_id: UUID,
    payload: StatementImport,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[StatementImportResult]:
    """Import statement rows, reporting what looked like a duplicate."""
    await require_permission(access, "accounting.write", session, request.app.state.settings)
    result = await import_statement_rows(
        session,
        business_id=access.business.id,
        bank_account_id=bank_account_id,
        rows=[row.model_dump() for row in payload.rows],
        force=payload.force,
    )
    await session.commit()
    return DataResponse(data=StatementImportResult.model_validate(result))


@router.post(
    "/businesses/{business_id}/accounting/bank-accounts/{bank_account_id}/statement-extract",
    response_model=DataResponse[StatementExtractionResult],
    responses=problem_responses([404, 422, 503]),
    tags=["accounting"],
)
async def post_statement_extract(
    bank_account_id: UUID,
    file: Annotated[UploadFile, File()],
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[StatementExtractionResult]:
    """Read a statement PDF into reviewable rows. Writes nothing.

    The rows come back for a person to check and then submit to
    `statement-import`, which is the only path that writes. Keeping extraction
    and import apart is deliberate: a model reading a PDF can be wrong in ways
    that look right, so its output is a proposal, never a posting.
    """
    # Extraction writes nothing, but it spends money and reads a file against a
    # specific account, so it takes the same gate as the import it feeds.
    await require_permission(access, "accounting.write", session, request.app.state.settings)
    await _get_bank_account(
        session, business_id=access.business.id, bank_account_id=bank_account_id
    )

    settings = request.app.state.settings
    api_key = await deployment_settings.effective(
        session, "anthropic_api_key", settings=settings
    )
    if not api_key:
        raise deployment_settings.not_configured(
            "anthropic_api_key",
            problem_type="pdf-reading-not-configured",
            title="PDF statement reading is not configured",
            also="CSV import still works.",
        )

    data = await file.read()
    client = anthropic.AsyncAnthropic(api_key=api_key)
    # Recorded as a run of the statement reader, so the spend counts against
    # the business's AI budget and shows on the agent's page. The run row is
    # the only thing this route writes, hence the commits below.
    failure: StatementExtractionError | None = None
    try:
        async with recorded_run(
            session,
            business_id=access.business.id,
            agent_key="statement_reader",
            trigger_type="manual",
            input={"bank_account_id": str(bank_account_id), "bytes": len(data)},
        ) as run:
            try:
                extraction = await extract_statement(data, client=client)
            except StatementExtractionError as exc:
                failure = exc
                run.set_output({"error": str(exc)})
            else:
                run.set_output({
                    "rows": len(extraction.rows),
                    "rejected": len(extraction.rejected),
                    "balances": extraction.balances,
                })
    except AgentUnavailable:
        await session.commit()
        raise
    await session.commit()
    if failure is not None:
        raise ApplicationError(
            status_code=422,
            problem_type="statement-unreadable",
            title="That statement could not be read",
            detail=str(failure),
        ) from failure

    return DataResponse(
        data=StatementExtractionResult(
            rows=[
                ExtractedStatementRow(
                    transaction_date=row.transaction_date,
                    amount=row.amount,
                    description=row.description,
                    external_id=row.external_id,
                )
                for row in extraction.rows
            ],
            rejected=[
                RejectedStatementRow(reason=item.reason, raw=item.raw)
                for item in extraction.rejected
            ],
            opening_balance=extraction.opening_balance,
            closing_balance=extraction.closing_balance,
            rows_total=extraction.rows_total,
            control_total_difference=extraction.control_total_difference,
            balances=extraction.balances,
            period_start=extraction.period_start,
            period_end=extraction.period_end,
            account_hint=extraction.account_hint,
            model=extraction.model,
        )
    )


@router.get(
    "/businesses/{business_id}/accounting/bank-accounts/{bank_account_id}/transactions",
    response_model=DataResponse[list[BankTransaction]],
    response_model_exclude_none=True,
    responses=problem_responses([404]),
    tags=["accounting"],
)
async def get_bank_transactions(
    bank_account_id: UUID,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[list[BankTransaction]]:
    rows = await list_bank_transactions(
        session, business_id=access.business.id, bank_account_id=bank_account_id
    )
    return DataResponse(data=[BankTransaction.model_validate(r) for r in rows])


# ---------------------------------------------------------------------------
# Reconciliation lifecycle
# ---------------------------------------------------------------------------

#: These routes deliberately do not use `response_model_exclude_none`. On a
#: matching screen "this side is absent" is the fact being displayed, and a
#: field that disappears from the payload is harder for a client to render than
#: an explicit null.


class ReconciliationBankLine(BaseModel):
    id: UUID
    transaction_date: date
    description: str | None = None
    amount: Decimal
    counterparty_name: str | None = None
    external_id: str | None = None
    journal_entry_id: UUID | None = None


class ReconciliationBookLine(BaseModel):
    id: UUID
    journal_entry_id: UUID
    entry_number: str
    entry_date: date
    description: str | None = None
    debit: Decimal
    credit: Decimal
    #: `debit - credit`, so a statement line and a book line can be compared
    #: without the client having to know which side of the ledger a bank
    #: account sits on.
    amount: Decimal


class ExcludedBankLine(ReconciliationBankLine):
    excluded_at: datetime
    excluded_reason: str | None = None


class ReconciliationItem(BaseModel):
    item_id: UUID
    amount: Decimal
    bank_transaction: ReconciliationBankLine | None = None
    journal_line: ReconciliationBookLine | None = None


class ReconciliationSummary(BaseModel):
    id: UUID
    reconciliation_number: str
    status: str
    bank_account_id: UUID
    statement_starts_on: date | None = None
    statement_ends_on: date | None = None
    statement_opening_balance: Decimal
    statement_closing_balance: Decimal
    #: Opening balance plus every statement line this reconciliation accounts for.
    cleared_balance: Decimal
    #: What the closing balance still cannot explain. Zero permits closing.
    difference: Decimal
    can_close: bool
    item_count: int = 0
    reconciled_at: datetime | None = None
    reconciled_by_user_id: UUID | None = None
    reopened_at: datetime | None = None
    reopened_by_user_id: UUID | None = None
    created_at: datetime
    updated_at: datetime


class ReconciliationView(ReconciliationSummary):
    bank_account_name: str
    currency: str
    ledger_account_id: UUID | None = None
    ledger_account_code: str | None = None
    ledger_account_name: str | None = None
    #: Items with both sides resolved.
    matched: list[ReconciliationItem]
    #: Items with one side only — a statement line the books have not caught
    #: up with, or the reverse. Cleared, but not evidence of a pair.
    one_sided: list[ReconciliationItem]
    unmatched_bank_lines: list[ReconciliationBankLine]
    unmatched_book_lines: list[ReconciliationBookLine]
    #: Lines in the period taken off the statement (duplicate imports, say).
    #: Not counted anywhere; listed so a mistaken exclusion can be restored.
    excluded_bank_lines: list[ExcludedBankLine] = []


class ReconciliationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    statement_starts_on: date
    statement_ends_on: date
    #: Both balances are required. Without them there is no equation to
    #: satisfy, and a reconciliation that cannot be out of balance cannot be
    #: in balance either.
    statement_opening_balance: Decimal
    statement_closing_balance: Decimal


class ReconciliationAutoMatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: How far a statement line and a book line may sit apart and still be the
    #: same event. A cheque clearing five days after it is written is normal.
    window_days: int = Field(default=7, ge=0, le=90)


class AutoMatchPair(BaseModel):
    item_id: UUID
    bank_transaction_id: UUID
    journal_line_id: UUID
    amount: Decimal
    #: 1 = same amount and same day. 2 = same amount within the window.
    tier: int
    transaction_date: date
    entry_date: date
    description: str | None = None


class AutoMatchAmbiguity(BaseModel):
    #: "statement" or "book" — which side has more than one candidate.
    side: str
    bank_transaction_id: UUID | None = None
    journal_line_id: UUID | None = None
    amount: Decimal
    on: date
    candidate_count: int
    reason: str


class AutoMatchResult(BaseModel):
    window_days: int
    matched_count: int
    tier_1_count: int
    tier_2_count: int
    matched: list[AutoMatchPair]
    #: What was deliberately left for a person. A wrong automatic match hides a
    #: real discrepancy behind a screen that looks finished.
    ambiguous: list[AutoMatchAmbiguity]
    reconciliation: ReconciliationView


class ReconciliationMatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Either side may be null for a one-sided item, but not both.
    bank_transaction_id: UUID | None = None
    journal_line_id: UUID | None = None


class ReconciliationUnmatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: UUID


class StatementBalancesUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Leave either out to keep it as it is.
    statement_opening_balance: Decimal | None = None
    statement_closing_balance: Decimal | None = None
    #: Why the figure changed, kept in the audit log.
    reason: str | None = Field(default=None, max_length=500)


class BankTransactionExclude(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Why the line does not belong on the statement, kept with the line and
    #: in the audit log. Required: an exclusion nobody can explain later looks
    #: exactly like a line someone hid.
    reason: str = Field(min_length=1, max_length=500)


class BankTransactionExclusion(BaseModel):
    id: UUID
    bank_account_id: UUID
    transaction_date: date
    description: str | None = None
    amount: Decimal
    currency: str
    external_id: str | None = None
    #: Set while the line is excluded; null once restored.
    excluded_at: datetime | None = None
    excluded_reason: str | None = None


@router.post(
    "/businesses/{business_id}/accounting/bank-accounts/{bank_account_id}/reconciliations",
    response_model=DataResponse[ReconciliationView],
    status_code=status.HTTP_201_CREATED,
    responses=problem_responses([404, 422]),
    tags=["accounting"],
)
async def post_reconciliation(
    bank_account_id: UUID,
    payload: ReconciliationCreate,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[ReconciliationView]:
    """Open a draft reconciliation against one statement period."""
    await require_permission(access, "accounting.write", session, request.app.state.settings)
    view = await create_reconciliation(
        session,
        business_id=access.business.id,
        bank_account_id=bank_account_id,
        statement_starts_on=payload.statement_starts_on,
        statement_ends_on=payload.statement_ends_on,
        statement_opening_balance=payload.statement_opening_balance,
        statement_closing_balance=payload.statement_closing_balance,
    )
    await session.commit()
    return DataResponse(data=ReconciliationView.model_validate(view))


@router.get(
    "/businesses/{business_id}/accounting/bank-accounts/{bank_account_id}/reconciliations",
    response_model=DataResponse[list[ReconciliationSummary]],
    responses=problem_responses([404]),
    tags=["accounting"],
)
async def get_reconciliations(
    bank_account_id: UUID,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[list[ReconciliationSummary]]:
    """Newest first, each already stating what it still cannot explain."""
    rows = await list_reconciliations(
        session, business_id=access.business.id, bank_account_id=bank_account_id
    )
    return DataResponse(data=[ReconciliationSummary.model_validate(row) for row in rows])


@router.get(
    "/businesses/{business_id}/accounting/reconciliations/{reconciliation_id}",
    response_model=DataResponse[ReconciliationView],
    responses=problem_responses([404]),
    tags=["accounting"],
)
async def get_reconciliation(
    reconciliation_id: UUID,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[ReconciliationView]:
    """The working view: both columns, what is matched, and the gap."""
    view = await reconciliation_view(
        session, business_id=access.business.id, reconciliation_id=reconciliation_id
    )
    return DataResponse(data=ReconciliationView.model_validate(view))


@router.post(
    "/businesses/{business_id}/accounting/reconciliations/{reconciliation_id}/auto-match",
    response_model=DataResponse[AutoMatchResult],
    responses=problem_responses([404, 409]),
    tags=["accounting"],
)
async def post_reconciliation_auto_match(
    reconciliation_id: UUID,
    payload: ReconciliationAutoMatchRequest,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[AutoMatchResult]:
    """Match what is unambiguous, and report what was left for a person."""
    await require_permission(access, "accounting.write", session, request.app.state.settings)
    result = await auto_match_reconciliation(
        session,
        business_id=access.business.id,
        reconciliation_id=reconciliation_id,
        window_days=payload.window_days,
    )
    await session.commit()
    return DataResponse(data=AutoMatchResult.model_validate(result))


@router.post(
    "/businesses/{business_id}/accounting/reconciliations/{reconciliation_id}/match",
    response_model=DataResponse[ReconciliationView],
    responses=problem_responses([404, 409, 422]),
    tags=["accounting"],
)
async def post_reconciliation_match(
    reconciliation_id: UUID,
    payload: ReconciliationMatchRequest,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[ReconciliationView]:
    """Match by hand what auto-matching would not guess at."""
    await require_permission(access, "accounting.write", session, request.app.state.settings)
    view = await match_reconciliation_item(
        session,
        business_id=access.business.id,
        reconciliation_id=reconciliation_id,
        bank_transaction_id=payload.bank_transaction_id,
        journal_line_id=payload.journal_line_id,
    )
    await session.commit()
    return DataResponse(data=ReconciliationView.model_validate(view))


@router.post(
    "/businesses/{business_id}/accounting/reconciliations/{reconciliation_id}/unmatch",
    response_model=DataResponse[ReconciliationView],
    responses=problem_responses([404, 409]),
    tags=["accounting"],
)
async def post_reconciliation_unmatch(
    reconciliation_id: UUID,
    payload: ReconciliationUnmatchRequest,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[ReconciliationView]:
    """Undo a match, returning both sides to the unmatched columns."""
    await require_permission(access, "accounting.write", session, request.app.state.settings)
    view = await unmatch_reconciliation_item(
        session,
        business_id=access.business.id,
        reconciliation_id=reconciliation_id,
        item_id=payload.item_id,
    )
    await session.commit()
    return DataResponse(data=ReconciliationView.model_validate(view))


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "req_unknown")


@router.patch(
    "/businesses/{business_id}/accounting/reconciliations/{reconciliation_id}",
    response_model=DataResponse[ReconciliationView],
    responses=problem_responses([404, 409, 422]),
    tags=["accounting"],
)
async def patch_reconciliation(
    reconciliation_id: UUID,
    payload: StatementBalancesUpdate,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[ReconciliationView]:
    """Correct an open reconciliation's statement opening or closing balance."""
    await require_permission(access, "accounting.write", session, request.app.state.settings)
    view = await update_statement_balances(
        session,
        business_id=access.business.id,
        reconciliation_id=reconciliation_id,
        principal=principal,
        request_id=_request_id(request),
        statement_opening_balance=payload.statement_opening_balance,
        statement_closing_balance=payload.statement_closing_balance,
        reason=payload.reason,
    )
    await session.commit()
    return DataResponse(data=ReconciliationView.model_validate(view))


@router.post(
    "/businesses/{business_id}/accounting/bank-transactions/{bank_transaction_id}/exclude",
    response_model=DataResponse[BankTransactionExclusion],
    responses=problem_responses([404, 409, 422]),
    tags=["accounting"],
)
async def post_bank_transaction_exclude(
    bank_transaction_id: UUID,
    payload: BankTransactionExclude,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[BankTransactionExclusion]:
    """Take a statement line off the statement, such as a duplicate import.

    Refused while the line is matched in a reconciliation. The line is kept, so
    re-importing the same statement still skips it, and it can be restored.
    """
    await require_permission(access, "accounting.write", session, request.app.state.settings)
    line = await exclude_bank_transaction(
        session,
        business_id=access.business.id,
        bank_transaction_id=bank_transaction_id,
        principal=principal,
        request_id=_request_id(request),
        reason=payload.reason,
    )
    await session.commit()
    return DataResponse(data=BankTransactionExclusion.model_validate(line))


@router.post(
    "/businesses/{business_id}/accounting/bank-transactions/{bank_transaction_id}/restore",
    response_model=DataResponse[BankTransactionExclusion],
    responses=problem_responses([404, 409]),
    tags=["accounting"],
)
async def post_bank_transaction_restore(
    bank_transaction_id: UUID,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[BankTransactionExclusion]:
    """Put an excluded statement line back on the statement."""
    await require_permission(access, "accounting.write", session, request.app.state.settings)
    line = await restore_bank_transaction(
        session,
        business_id=access.business.id,
        bank_transaction_id=bank_transaction_id,
        principal=principal,
        request_id=_request_id(request),
    )
    await session.commit()
    return DataResponse(data=BankTransactionExclusion.model_validate(line))


@router.post(
    "/businesses/{business_id}/accounting/reconciliations/{reconciliation_id}/close",
    response_model=DataResponse[ReconciliationView],
    responses=problem_responses([404, 409]),
    tags=["accounting"],
)
async def post_reconciliation_close(
    reconciliation_id: UUID,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[ReconciliationView]:
    """Attest that the statement and the books agree.

    Refuses on any difference. Everywhere else in this codebase an unexplained
    figure waits in a review queue; here it cannot, because closing is a claim
    that nothing is left to explain.
    """
    await require_permission(access, "accounting.write", session, request.app.state.settings)
    view = await close_reconciliation(
        session,
        business_id=access.business.id,
        reconciliation_id=reconciliation_id,
        user_id=principal.profile_id,
    )
    await session.commit()
    return DataResponse(data=ReconciliationView.model_validate(view))


@router.post(
    "/businesses/{business_id}/accounting/reconciliations/{reconciliation_id}/reopen",
    response_model=DataResponse[ReconciliationView],
    responses=problem_responses([404, 409]),
    tags=["accounting"],
)
async def post_reconciliation_reopen(
    reconciliation_id: UUID,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[ReconciliationView]:
    """Undo a closure, on the record.

    A re-imported statement or a wrong match is an honest mistake; trapping it
    pushes people into posting fake adjusting entries instead.
    """
    await require_permission(access, "accounting.write", session, request.app.state.settings)
    view = await reopen_reconciliation(
        session,
        business_id=access.business.id,
        reconciliation_id=reconciliation_id,
        user_id=principal.profile_id,
    )
    await session.commit()
    return DataResponse(data=ReconciliationView.model_validate(view))


@router.post(
    "/businesses/{business_id}/accounting/reconciliations/{reconciliation_id}/propose-matches",
    response_model=DataResponse[list[dict]],
    responses=problem_responses([404, 409]),
    tags=["accounting"],
)
async def post_propose_matches(
    reconciliation_id: UUID,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[list[dict]]:
    """Ask the agent to weigh in on what auto-matching would not guess at.

    Writes proposals only. Approving one is what actually matches anything.
    """
    await require_permission(access, "accounting.write", session, request.app.state.settings)
    await propose_matches(
        session, business_id=access.business.id, reconciliation_id=reconciliation_id
    )
    await session.commit()
    pending = await list_proposals(session, business_id=access.business.id, status="pending")
    return DataResponse(
        data=[p for p in pending if p.get("action") == "match_bank_line"]
    )


class CandidateBookLine(BaseModel):
    id: UUID
    journal_entry_id: UUID
    entry_number: str
    entry_date: date
    description: str | None = None
    debit: Decimal
    credit: Decimal
    amount: Decimal


@router.get(
    "/businesses/{business_id}/accounting/reconciliations/{reconciliation_id}/candidate-book-lines",
    response_model=DataResponse[list[CandidateBookLine]],
    responses=problem_responses([404]),
    tags=["accounting"],
)
async def get_candidate_book_lines(
    reconciliation_id: UUID,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
    query: str | None = None,
    amount: Decimal | None = None,
) -> DataResponse[list[CandidateBookLine]]:
    """Unmatched book lines on this account from any period.

    The working view is period-scoped, which is right. This is how a cheque
    written last month and cleared this month gets reached.
    """
    lines = await candidate_book_lines(
        session,
        business_id=access.business.id,
        reconciliation_id=reconciliation_id,
        query=query,
        amount=amount,
    )
    return DataResponse(data=[CandidateBookLine.model_validate(line) for line in lines])


# ── Written by hand: entries, accounts, bank lines ───────────────────────────


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "req_unknown")


IdempotencyKey = Annotated[
    str | None, Header(alias="Idempotency-Key", min_length=1, max_length=255)
]


class CategorizedBankTransaction(BaseModel):
    entry: JournalEntryDetail
    #: The open reconciliation it was matched in, if one covered its date.
    matched_in: str | None = None


@router.post(
    "/businesses/{business_id}/accounting/journal-entries",
    response_model=DataResponse[JournalEntryDetail],
    response_model_exclude_none=True,
    status_code=status.HTTP_201_CREATED,
    responses=problem_responses([404, 409, 422]),
    tags=["accounting"],
)
async def post_manual_journal_entry(
    payload: ManualJournalEntryCreate,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
    idempotency_key: IdempotencyKey = None,
) -> DataResponse[JournalEntryDetail]:
    """Post a balanced entry written by hand. No AR or AP lines."""
    await require_permission(access, "accounting.write", session, request.app.state.settings)
    entry = await create_manual_entry(
        session, access=access, payload=payload, principal=principal,
        request_id=_request_id(request), idempotency_key=idempotency_key,
    )
    await session.commit()
    return DataResponse(data=JournalEntryDetail.model_validate(entry))


@router.post(
    "/businesses/{business_id}/accounting/journal-entries/{entry_id}/reverse",
    response_model=DataResponse[JournalEntryDetail],
    response_model_exclude_none=True,
    status_code=status.HTTP_201_CREATED,
    responses=problem_responses([404, 409, 422]),
    tags=["accounting"],
)
async def post_reverse_journal_entry(
    entry_id: UUID,
    payload: JournalEntryReversal,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[JournalEntryDetail]:
    """Undo a hand-written entry with its mirror image. Returns the reversal."""
    await require_permission(access, "accounting.write", session, request.app.state.settings)
    reversal = await reverse_entry(
        session, access=access, entry_id=entry_id, payload=payload,
        principal=principal, request_id=_request_id(request),
    )
    await session.commit()
    return DataResponse(data=JournalEntryDetail.model_validate(reversal))


@router.post(
    "/businesses/{business_id}/accounting/ledger-accounts",
    response_model=DataResponse[LedgerAccount],
    response_model_exclude_none=True,
    status_code=status.HTTP_201_CREATED,
    responses=problem_responses([404, 409, 422]),
    tags=["accounting"],
)
async def post_ledger_account(
    payload: LedgerAccountCreate,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
    idempotency_key: IdempotencyKey = None,
) -> DataResponse[LedgerAccount]:
    """Add an account to the chart. Banks go through bank accounts instead."""
    await require_permission(access, "accounting.write", session, request.app.state.settings)
    account = await create_ledger_account(
        session, access=access, payload=payload, principal=principal,
        request_id=_request_id(request), idempotency_key=idempotency_key,
    )
    await session.commit()
    return DataResponse(data=LedgerAccount.model_validate(account))


@router.patch(
    "/businesses/{business_id}/accounting/ledger-accounts/{account_id}",
    response_model=DataResponse[LedgerAccount],
    response_model_exclude_none=True,
    responses=problem_responses([404, 409, 422]),
    tags=["accounting"],
)
async def patch_ledger_account(
    account_id: UUID,
    payload: LedgerAccountPatch,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[LedgerAccount]:
    """Rename or renumber an account. Its type cannot change."""
    await require_permission(access, "accounting.write", session, request.app.state.settings)
    account = await update_ledger_account(
        session, access=access, account_id=account_id, payload=payload,
        principal=principal, request_id=_request_id(request),
    )
    await session.commit()
    return DataResponse(data=LedgerAccount.model_validate(account))


@router.post(
    "/businesses/{business_id}/accounting/bank-transactions/{transaction_id}/categorize",
    response_model=DataResponse[CategorizedBankTransaction],
    response_model_exclude_none=True,
    status_code=status.HTTP_201_CREATED,
    responses=problem_responses([404, 409, 422]),
    tags=["accounting"],
)
async def post_categorize_bank_transaction(
    transaction_id: UUID,
    payload: BankTransactionCategorize,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[CategorizedBankTransaction]:
    """Book an unmatched statement line against an account, and match it."""
    await require_permission(access, "accounting.write", session, request.app.state.settings)
    result = await categorize_bank_transaction(
        session, access=access, bank_transaction_id=transaction_id, payload=payload,
        principal=principal, request_id=_request_id(request),
    )
    await session.commit()
    return DataResponse(data=CategorizedBankTransaction.model_validate(result))
