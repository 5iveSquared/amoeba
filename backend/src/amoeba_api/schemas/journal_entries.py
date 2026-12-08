"""Request bodies for the entries and accounts a person writes by hand."""

from datetime import date
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

#: Money as a person types it: two decimals, never negative. The side of the
#: entry says which way it runs, so a sign would only be a second way to say it.
Money = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=2)]


class ManualJournalLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ledger_account_id: UUID
    debit: Money = Decimal("0")
    credit: Money = Decimal("0")
    description: str | None = Field(default=None, max_length=500)


class ManualJournalEntryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entry_date: date
    description: str = Field(min_length=1, max_length=500)
    #: Outside evidence for the entry, such as the bank line's description.
    reference: str | None = Field(default=None, max_length=500)
    lines: list[ManualJournalLine] = Field(min_length=2, max_length=50)


class JournalEntryReversal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reversal_date: date | None = None
    reason: str = Field(min_length=1, max_length=1000)


class LedgerAccountCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    account_type: str
    account_code: str | None = Field(default=None, min_length=1, max_length=40)
    parent_account_id: UUID | None = None


class LedgerAccountPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    account_code: str | None = Field(default=None, min_length=1, max_length=40)


class BankTransactionCategorize(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ledger_account_id: UUID
    #: Defaults to the bank line's own description.
    description: str | None = Field(default=None, max_length=500)
