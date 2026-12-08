"""Request and response models for tax periods and the review queue."""

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class TaxCodeSummary(BaseModel):
    """One selectable tax code, for a document line's tax picker."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tax_code: str
    name: str
    direction: str


class TaxPeriodSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    period_code: str
    tax_year: int
    starts_on: date
    ends_on: date
    #: `open` accepts postings; `locked` holds them for review. The Tax Prep
    #: states (`under_review`, `frozen`, `filed`) are not reachable yet.
    status: str
    basis: str
    jurisdiction: str | None = None
    locked_at: datetime | None = None
    created_at: datetime


class ReviewItemDetail(BaseModel):
    """A document held for review, with the reason in plain language."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    source_type: str
    source_id: UUID
    source_line_id: UUID | None = None
    reason_code: str
    detail: str
    status: str
    resolution: str | None = None
    resolved_at: datetime | None = None
    created_at: datetime


class ProposalDetail(BaseModel):
    """A fix the agent drafted, awaiting a human decision."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    review_item_id: UUID
    source_type: str
    source_id: UUID
    action: str
    parameters: dict = {}
    #: Why the agent thinks this, in language an approver can check.
    rationale: str
    #: The journal and tax lines this fix would produce.
    preview: dict = {}
    confidence: Decimal | None = None
    #: `agent` when the model drafted it, `rule` when a promoted rule did.
    origin: str
    rule_id: UUID | None = None
    model: str | None = None
    pattern_key: str | None = None
    status: str
    expires_at: datetime
    is_expired: bool = False
    decided_at: datetime | None = None
    decision_note: str | None = None
    applied_at: datetime | None = None
    created_at: datetime


class ProposalDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str | None = None


class PromotionCandidate(BaseModel):
    """A pattern approved often and consistently enough to offer automating."""

    model_config = ConfigDict(from_attributes=True)

    pattern_key: str
    approvals: int
    action: str
    parameters: dict | None = None
    example_rationale: str | None = None


class PromotionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pattern_key: str


class RuleDetail(BaseModel):
    """A standing authorisation a person granted for one pattern."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    pattern_key: str
    reason_code: str
    action: str
    parameters: dict = {}
    approvals_observed: int
    promoted_at: datetime
    active: bool
    revoked_at: datetime | None = None
    applications_count: int
    last_applied_at: datetime | None = None
    created_at: datetime
