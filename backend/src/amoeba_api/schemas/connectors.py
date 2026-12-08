from __future__ import annotations

import re
import uuid
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


class GmailSyncHealth(BaseModel):
    """How far behind the inbox is, and whether anything is catching it up.

    This model exists because of a silence. A business's connection was
    `active` and its token had refreshed that morning, while
    `inbox_synced_through` was forty days old with 237 inbox messages waiting
    behind it: no push watch had ever been registered, no scheduled job was
    calling `scan-all`, and the only trigger left was a person pressing Scan.
    The UI showed a healthy connection above an empty bill list, so the only
    conclusion available to the user was that Amoeba was broken.

    Every field here is something that was knowable and unsaid.
    """

    #: How far the inbox has been read. Null means not once.
    inbox_synced_through: Optional[datetime] = None
    #: How long ago that was, in hours. Null when there is no watermark.
    hours_behind: Optional[float] = None
    #: True when the inbox is behind enough to be worth a person's attention, or
    #: has never been read at all. False only for a mailbox that is genuinely
    #: current, so the UI can stay quiet exactly then.
    is_stale: bool
    #: The threshold `is_stale` was decided against, so the UI does not restate
    #: a policy the backend owns.
    stale_after_hours: int
    #: Whether this deployment has a Pub/Sub topic at all. False means push can
    #: never work here and polling is the only path — a deployment fact, not a
    #: fault of this connection, and the UI says so differently.
    push_configured: bool
    #: Whether a live watch is registered for this mailbox right now.
    push_registered: bool
    pubsub_watch_expiry: Optional[datetime] = None
    #: Whether a manual scan would do anything if it were pressed now.
    can_scan: bool
    #: Gmail's own estimate of how many inbox messages sit past the watermark.
    #: Probed only for a mailbox already known to be stale, and null whenever
    #: Gmail would not say — reporting state must never fail with the state.
    backlog_estimate: Optional[int] = None
    #: How many messages one scan reads, so "scan again" is an honest
    #: instruction rather than a guess at how many presses it will take.
    scan_limit: int


class GmailConnection(BaseModel):
    id: uuid.UUID
    business_id: uuid.UUID
    gmail_address: str
    #: Retained alongside `status` because `components/commerce/types.ts`
    #: consumes it. It is the generated column, so it is false for a connection
    #: that merely needs re-authorizing — which is exactly the case `status`
    #: exists to describe.
    is_active: bool
    #: `disconnected` is deliberately absent: the status endpoint returns null
    #: for those rows, so the value is never serialised. A row that somehow
    #: reached here carrying it is a bug, and failing validation is the right
    #: way to find out.
    #: Required, with no default: the only producer always supplies it, and a
    #: default would let a dict that carries no `status` at all -- one from
    #: `get_connection_by_business`, whose column list has none -- validate
    #: silently as active. That is the exact confusion this field exists to end.
    status: Literal["active", "needs_reauth"]
    needs_reauth_at: Optional[datetime] = None
    pubsub_watch_expiry: Optional[datetime] = None
    token_expires_at: Optional[datetime] = None
    #: How far the inbox has been read. Also on `sync`, and kept here because
    #: it is a column of this row and the one fact a caller is most likely to
    #: want without unpacking the health block.
    inbox_synced_through: Optional[datetime] = None
    created_at: datetime
    #: Absent only when the row could not be read at all. Optional so a caller
    #: that builds this model from a bare projection still validates.
    sync: Optional[GmailSyncHealth] = None


class GmailAuthUrl(BaseModel):
    url: str


class GmailSenderTrust(BaseModel):
    id: uuid.UUID
    business_id: uuid.UUID
    sender_email: str
    approve_count: int
    dismiss_count: int
    is_trusted: bool
    updated_at: datetime


class EmailInboxItem(BaseModel):
    id: uuid.UUID
    business_id: uuid.UUID
    gmail_message_id: str
    sender_email: str
    sender_name: Optional[str] = None
    subject: Optional[str] = None
    received_at: Optional[datetime] = None
    classification: Optional[str] = None
    confidence: Optional[Decimal] = None
    extracted_vendor: Optional[str] = None
    extracted_amount: Optional[Decimal] = None
    extracted_currency: Optional[str] = None
    extracted_due_date: Optional[date] = None
    status: str
    draft_invoice_id: Optional[uuid.UUID] = None
    reviewed_at: Optional[datetime] = None
    last_reminder_sent_at: Optional[datetime] = None
    created_at: datetime
    #: Which model read this email, and when. Surfaced so a reviewer looking at
    #: a suspicious draft can see what produced it. The verbatim response
    #: (`classifier_raw`) is deliberately *not* exposed here: it is untrusted
    #: text from an external sender and belongs in an audit view, not in the
    #: payload that renders the inbox.
    classifier_model: Optional[str] = None
    classified_at: Optional[datetime] = None


#: Anything further from today than this is not a due date the model read off an
#: email — it is a hallucination or an injected value. Five years, in days.
MAX_DUE_DATE_DRIFT_DAYS = 5 * 366

#: A single bill larger than this is not something a drafting layer should
#: record unattended, whatever the model claims the email said.
MAX_EXTRACTED_AMOUNT = Decimal("100000000")

_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")
_NON_NUMERIC = re.compile(r"[^0-9.\-]")


class EmailClassification(BaseModel):
    """The only shape a model response is allowed to take on its way to the DB.

    `email_inbox_items` stores `confidence` in `numeric(4,3)`,
    `extracted_amount` in `numeric(20,6)` and `extracted_due_date` in `date`.
    Before this model existed, `json.loads` output went straight into those
    columns, so `"1,234.56"` or `"next Tuesday"` raised inside the driver and
    took down the whole scan, and `"United States Dollars"` propagated into
    `vendor_bills.currency`. Everything the model says is parsed and bounded
    here first; a value that will not validate is dropped, never coerced
    silently into something plausible.
    """

    # Extra keys are ignored rather than rejected: an injected response often
    # carries invented fields, and refusing the whole object for that would
    # discard classifications that are otherwise fine. The fields below are the
    # only ones anything downstream reads.
    model_config = ConfigDict(extra="ignore")

    classification: Literal["bill", "invoice", "receipt"]
    confidence: float = Field(ge=0.0, le=1.0)
    vendor: Optional[str] = Field(default=None, max_length=200)
    amount: Optional[Decimal] = Field(default=None, ge=0, le=MAX_EXTRACTED_AMOUNT)
    currency: Optional[str] = Field(default=None, pattern=r"^[A-Z]{3}$")
    due_date: Optional[date] = None

    @field_validator("vendor", mode="before")
    @classmethod
    def _clean_vendor(cls, value: Any) -> Any:
        """Strip control characters and truncate rather than reject.

        The vendor name is echoed into an outbound email subject and body
        (`services/gmail_sender.send_ap_reminders`), so CR/LF here is a header
        injection vector. It is stripped at the boundary as well as at the
        point of use. Over-long names are truncated because losing a real bill
        over a verbose vendor string is the worse failure.
        """
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("vendor must be a string")
        cleaned = _CONTROL_CHARACTERS.sub(" ", value)
        cleaned = " ".join(cleaned.split()).strip()
        return cleaned[:200] or None

    @field_validator("currency", mode="before")
    @classmethod
    def _normalise_currency(cls, value: Any) -> Any:
        """Uppercase an ISO code; leave anything else to fail the pattern.

        `"usd"` is a formatting slip and is accepted. `"United States Dollars"`
        or `"$"` is the model answering a different question than the one it
        was asked, and must not reach `vendor_bills.currency` — uppercasing
        leaves it failing `^[A-Z]{3}$`, which is the intent.
        """
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("currency must be a string")
        return value.strip().upper() or None

    @field_validator("amount", mode="before")
    @classmethod
    def _coerce_amount(cls, value: Any) -> Any:
        """Turn a formatted money string into a Decimal, or refuse it.

        Never hand the raw string to the driver. `"$1,234.56"` becomes
        `Decimal("1234.56")`; `"about four hundred"` raises.
        """
        if value is None or isinstance(value, (int, float, Decimal)):
            return value
        if not isinstance(value, str):
            raise ValueError("amount must be a number or a numeric string")

        candidate = value.strip()
        # "1.234,56" — the comma is the decimal separator when it follows the
        # last dot. Detected before separators are stripped, or the value would
        # silently become 1.23456.
        if "," in candidate and "." in candidate:
            if candidate.rindex(",") > candidate.rindex("."):
                candidate = candidate.replace(".", "").replace(",", ".")
        elif candidate.count(",") == 1 and len(candidate.split(",")[-1]) in (1, 2):
            candidate = candidate.replace(",", ".")

        candidate = _NON_NUMERIC.sub("", candidate)
        if not candidate or candidate.count(".") > 1:
            raise ValueError(f"amount {value!r} is not a number")
        try:
            return Decimal(candidate)
        except InvalidOperation as exc:
            raise ValueError(f"amount {value!r} is not a number") from exc

    @field_validator("due_date")
    @classmethod
    def _reject_implausible_due_date(cls, value: date | None) -> date | None:
        if value is None:
            return None
        if abs((value - date.today()).days) > MAX_DUE_DATE_DRIFT_DAYS:
            raise ValueError(f"due_date {value.isoformat()} is implausibly far from today")
        return value


class InboxItemApprove(BaseModel):
    extracted_vendor: Optional[str] = None
    extracted_amount: Optional[Decimal] = None
    extracted_currency: Optional[str] = None
    extracted_due_date: Optional[date] = None
    #: The amount the reviewer had on screen when they clicked approve. Approval
    #: is what turns a model guess into a financial record, so it has to be an
    #: approval *of a specific number*: if the stored amount changed between the
    #: render and the click — a later scan re-extracting the row, a concurrent
    #: edit — the human approved something that no longer exists and the request
    #: is rejected instead of drafting a bill nobody agreed to.
    reviewed_amount: Optional[Decimal] = None


class InboxList(BaseModel):
    pending_review: list[EmailInboxItem]
    auto_drafted: list[EmailInboxItem]


class ReminderResult(BaseModel):
    ar_sent: int
    ap_sent: int
    errors: list[str]


class WatchRenewalResult(BaseModel):
    renewed: int
    errors: list[str]
    #: False means no Pub/Sub topic is configured, so nothing was even
    #: attempted. Without this, "renewed 0, errors []" reads as a clean run on a
    #: deployment where push can never work at all.
    push_configured: bool = True


class ScanAllResult(BaseModel):
    scanned: int
    found: int
    #: Connections not scanned, or scanned and failed, each with why. A sweep
    #: that quietly skipped half the businesses and reported success is how a
    #: mailbox stops syncing without anyone noticing.
    skipped: list[str]
    #: Messages still waiting across the mailboxes that were scanned. Each scan
    #: is bounded, so a backlog drains over several sweeps and this is how the
    #: operator sees one being worked through rather than ignored.
    remaining: int = 0


class ScanResult(BaseModel):
    """What one manual scan did. Read out loud by the Inbox tab.

    `found` alone was the whole model, and on a mailbox forty days behind it
    said "Found 3 new items" while 187 messages were still unread — true, and
    the reason nobody pressed the button a second time.
    """

    #: Rows written: bills, invoices and receipts.
    found: int
    #: Messages read and put to the model this run.
    classified: int = 0
    #: Messages known to be still waiting. Non-zero means scan again.
    remaining: int = 0
    #: Messages this run could not read — Gmail refused the fetch, or the model
    #: could not be reached. These are retried next scan and hold the watermark
    #: where it is rather than being skipped.
    unread: int = 0
    #: Whether anything is left to do.
    complete: bool = True
    #: How far the inbox has now been read.
    synced_through: Optional[datetime] = None


class StripeConnection(BaseModel):
    """A connected Stripe account.

    The API key is not on this model and must never be added to it. A status
    screen has no use for the credential, and a projection that never carries it
    cannot leak it through a response model that forgot to exclude a field.
    """

    id: uuid.UUID
    #: Last four characters, so a person can match this against the key list in
    #: their Stripe dashboard without the key ever being handed back.
    key_last4: str
    #: `restricted` cannot create charges, refunds or payouts. `secret` can do
    #: anything the account can. Shown because it is the difference between a
    #: credential that reads the books and one that can move money.
    key_kind: Literal["restricted", "secret"]
    key_mode: Literal["test", "live"]
    stripe_account_id: str | None = None
    account_name: str | None = None
    #: What this key was observed to read at connect time, not what it was
    #: assumed to. A restricted key missing `payouts` will not sync payouts.
    granted_reads: list[str]
    status: Literal["active", "needs_reauth"]
    last_error: str | None = None
    verified_at: datetime | None = None
    created_at: datetime


class StripeConnectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Verified against Stripe before it is stored, and encrypted at rest. It is
    #: never returned by any endpoint.
    api_key: str


class SchedulerStatus(BaseModel):
    """Whether this deployment can authenticate its own scheduled jobs.

    Deliberately a boolean and a path. The token itself is never returned — a
    status endpoint has no use for it, and one that leaked it would hand any
    signed-in user the credential for every machine-driven endpoint.
    """

    configured: bool
    #: Where a scheduler should POST. Saves the operator assembling it by hand
    #: from a base URL they have to go and find.
    scan_path: str
