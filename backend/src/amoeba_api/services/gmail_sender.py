"""Compose and send emails via Gmail API. Used for invoices and reminders.

Every value interpolated into an outbound message here came from outside the
business. `customer_name` and `customer_email` reach the database through the
**unauthenticated** storefront checkout; `extracted_vendor` is model output
derived from an email a stranger sent. Both used to be f-stringed straight into
an HTML body and a `Subject` header on mail sent *from the owner's own Gmail
address* — so an anonymous caller chose markup in the owner's outgoing mail,
and a CR/LF in either could add headers to it.

So: HTML is assembled from escaped fragments, never from a text body run
through `.replace(chr(10), '<br>')`; headers are stripped of CR/LF and bounded;
and recipient addresses are validated before a send is attempted rather than
after Gmail rejects them.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import re
from datetime import date, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from html import escape
from collections.abc import Awaitable, Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, NamedTuple
from uuid import UUID

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.auth.claims import Principal
from amoeba_api.core.config import Settings
from amoeba_api.core.errors import ApplicationError
from amoeba_api.services import business_automation
from amoeba_api.services.audit import append_audit_event
from amoeba_api.services.gmail_auth import get_connection_by_business, get_valid_access_token

logger = logging.getLogger(__name__)

_GMAIL_SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"

#: RFC 5322 allows far longer, but nothing this system legitimately sends needs
#: it, and an unbounded header is a denial-of-service surface as well as an
#: injection one.
_MAX_HEADER_CHARS = 300

#: Deliberately stricter than RFC 5322. Addresses here come from a public
#: checkout form and from Gmail account metadata; anything exotic enough to
#: fail this is likelier to be an attack than a customer.
_ADDRESS_PATTERN = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,63}$")

#: A single scheduler run must not be able to mail an unbounded number of
#: people. Read defensively from settings — `AMOEBA_REMINDER_MAX_PER_RUN` is not
#: yet a declared field (`core/config.py` is owned by another change in this
#: wave), so this currently always resolves to the default.
DEFAULT_MAX_REMINDERS_PER_RUN = 200

#: Invoice statuses that mean "still owed". `paid` and `cancelled` are settled;
#: `draft` was never issued. Vocabulary confirmed against `services/invoices.py`
#: — `_POSTABLE`/`_PAYABLE` at `:41`, and the `paid`/`cancelled` transitions at
#: `:480` and `:510`.
_AR_REMINDABLE_STATUSES = ("posted",)

#: Bill statuses that mean "settled", from `services/vendor_bills.py` — the
#: `paid` transition at `:831` and the `void` transition at `:1018`.
_AP_SETTLED_BILL_STATUSES = ("paid", "void")


class ReminderOutcome(NamedTuple):
    """What a reminder run actually did.

    Both functions used to return a bare count and swallow every failure with
    `except Exception: pass`, while the endpoint hard-coded `errors=[]`. A
    completely broken Gmail connection reported success.
    """

    sent: int
    errors: list[str]


# ── Header and body safety ────────────────────────────────────────────────────


def _header_safe(value: str) -> str:
    r"""Make a value safe to assign to a MIME header.

    CR and LF end a header. A vendor name of ``Acme\r\nBcc: attacker@evil.com``
    interpolated into a ``Subject`` adds a recipient to mail sent from the
    owner's mailbox. Python's `email` package raises on some of these and
    silently folds others depending on the policy in force, so the value is
    stripped here rather than relied upon to fail loudly downstream.
    """
    collapsed = re.sub(r"[\r\n\t\x00-\x1f\x7f]+", " ", value)
    return " ".join(collapsed.split()).strip()[:_MAX_HEADER_CHARS]


def _valid_address(value: str | None) -> bool:
    if not value:
        return False
    candidate = value.strip()
    # A CR/LF in an address is header injection, not an unusual mailbox name.
    if candidate != _header_safe(candidate):
        return False
    return bool(_ADDRESS_PATTERN.match(candidate))


def _require_address(value: str | None, *, field: str) -> str:
    if not _valid_address(value):
        raise ApplicationError(
            status_code=422,
            problem_type="invalid-email-address",
            title="Invalid email address",
            detail=f"{field} is not a valid email address; nothing was sent.",
        )
    return str(value).strip()


def _paragraphs(*lines: str) -> str:
    """Wrap already-escaped fragments in paragraphs.

    Callers must escape before calling. The signature takes fragments rather
    than a finished text body on purpose: the old code built one plain-text
    body and turned it into HTML with ``body_text.replace(chr(10), '<br>')``,
    which re-injected any markup the text body had picked up from a customer or
    vendor name.
    """
    return "".join(f"<p>{line}</p>" for line in lines if line)


def _build_mime_message(
    *,
    to: str,
    from_address: str,
    subject: str,
    body_text: str,
    body_html: str,
) -> str:
    to_address = _require_address(to, field="Recipient address")
    sender_address = _require_address(from_address, field="Sender address")

    msg = MIMEMultipart("alternative")
    msg["To"] = to_address
    msg["From"] = sender_address
    msg["Subject"] = _header_safe(subject)
    msg.attach(MIMEText(body_text, "plain"))
    msg.attach(MIMEText(body_html, "html"))
    raw_bytes = msg.as_bytes()
    return base64.urlsafe_b64encode(raw_bytes).rstrip(b"=").decode("ascii")


async def send_email(
    *,
    access_token: str,
    to: str,
    from_address: str,
    subject: str,
    body_text: str,
    body_html: str,
) -> None:
    raw = _build_mime_message(
        to=to,
        from_address=from_address,
        subject=subject,
        body_text=body_text,
        body_html=body_html,
    )
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            _GMAIL_SEND_URL,
            headers={"Authorization": f"Bearer {access_token}"},
            json={"raw": raw},
        )
        resp.raise_for_status()


# ── Invoice delivery ──────────────────────────────────────────────────────────


async def send_invoice_email(
    session: AsyncSession,
    settings: Settings,
    *,
    business_id: UUID,
    invoice_number: str,
    customer_email: str,
    customer_name: str | None,
    amount_due: str,
    currency: str,
    due_date: date | None,
) -> bool:
    """Send an invoice email via Gmail. Returns True if sent, False if no connection."""
    connection = await get_connection_by_business(session, business_id=business_id)
    if connection is None:
        return False

    token = await get_valid_access_token(
        session, settings, connection_id=connection["id"]
    )
    due_str = due_date.strftime("%b %d, %Y") if due_date else "upon receipt"
    safe_name = _header_safe(customer_name or "")
    salutation = f"Hi {safe_name}," if safe_name else "Hello,"
    number = _header_safe(invoice_number or "")
    money = f"{currency} {amount_due}"

    body_text = (
        f"{salutation}\n\n"
        f"Please find your invoice {number} for {money} "
        f"due {due_str}.\n\n"
        f"Thank you for your business.\n"
    )
    body_html = _paragraphs(
        escape(salutation),
        (
            f"Please find your invoice <strong>{escape(number)}</strong> "
            f"for <strong>{escape(money)}</strong> "
            f"due <strong>{escape(due_str)}</strong>."
        ),
        "Thank you for your business.",
    )

    await send_email(
        access_token=token,
        to=customer_email,
        from_address=connection["gmail_address"],
        subject=f"Invoice {number} — {money} due {due_str}",
        body_text=body_text,
        body_html=body_html,
    )
    return True


# ── Reminder runs ─────────────────────────────────────────────────────────────


def _max_per_run(settings: Settings) -> int:
    configured = getattr(settings, "reminder_max_per_run", None)
    if configured is None:
        return DEFAULT_MAX_REMINDERS_PER_RUN
    try:
        return max(int(configured), 0)
    except (TypeError, ValueError):
        return DEFAULT_MAX_REMINDERS_PER_RUN


def _reminder_principal(row: Any) -> Principal | None:
    """The person whose mailbox is being used, as the audit actor.

    A reminder run has no request principal — it is a scheduler job. The honest
    actor is the profile that connected the mailbox and thereby authorised
    sending on its behalf. If that is unknown (a connection made before the
    OAuth change that started recording it) the send still happens, but is
    logged rather than attributed to a fabricated actor.
    """
    profile_id = row["connected_by_profile_id"]
    if profile_id is None:
        return None
    return Principal(
        profile_id=profile_id,
        auth_user_id=profile_id,
        email=row["gmail_address"],
        display_name="Gmail reminder scheduler",
    )


async def _record_reminder_audit(
    session: AsyncSession,
    row: Any,
    *,
    action_key: str,
    resource_type: str,
    after_state: dict,
) -> None:
    """Mail sent on the owner's behalf has to be auditable (`PRD.md:5`)."""
    principal = _reminder_principal(row)
    if principal is None:
        logger.info(
            "gmail.reminder.unattributed",
            extra={"resource_id": str(row["id"]), "action": action_key},
        )
        return
    await append_audit_event(
        session,
        business_id=row["business_id"],
        principal=principal,
        action_key=action_key,
        resource_type=resource_type,
        resource_id=row["id"],
        before_state=None,
        after_state=after_state,
        request_id="scheduler:send-reminders",
    )


def _business_filter(column: str, business_id: UUID | None) -> str:
    return f"AND {column} = :business_id" if business_id is not None else ""


def _reminder_targets() -> list[date]:
    """The due dates a reminder goes out on: three days ahead, one day late."""
    today = date.today()
    return [today + timedelta(days=3), today - timedelta(days=1)]


async def _due_ar_rows(
    session: AsyncSession,
    settings: Settings,
    *,
    business_id: UUID | None,
    limit: int | None,
) -> list[Any]:
    """The invoices a reminder run would chase, without chasing them.

    One query shared by the send and by the Run now preview, so "who would be
    emailed" cannot be computed differently from who then is. Reads under
    whatever tenant context the session carries.
    """
    limit = _max_per_run(settings) if limit is None else max(limit, 0)
    targets = _reminder_targets()
    # The customer's name and address live on the party, not the invoice: the
    # primary email contact, joined exactly as the invoice screen joins it
    # (`services/invoices.py` `_build_detail`). The old query named
    # `i.customer_email`, a column `invoices` has never had.
    return list((await session.execute(text(f"""
        SELECT i.id, i.business_id, i.invoice_number, i.currency,
               i.amount_due, i.due_date,
               pc.value AS customer_email, p.display_name AS customer_name,
               gc.id AS conn_id, gc.gmail_address, gc.connected_by_profile_id,
               b.display_name AS business_name
        FROM amoeba.invoices i
        JOIN amoeba.gmail_connections gc ON gc.business_id = i.business_id AND gc.is_active = true
        LEFT JOIN amoeba.businesses b ON b.id = i.business_id
        LEFT JOIN amoeba.parties p
          ON p.id = i.customer_id AND p.business_id = i.business_id AND p.archived_at IS NULL
        JOIN amoeba.party_contacts pc
          ON pc.party_id = i.customer_id AND pc.business_id = i.business_id
         AND pc.contact_type = 'email' AND pc.is_primary AND pc.archived_at IS NULL
        WHERE i.status = ANY(:statuses)
          {_business_filter("i.business_id", business_id)}
          AND i.archived_at IS NULL
          -- Without this, a customer who has paid an invoice whose status was
          -- never advanced receives mail whose subject begins "OVERDUE:".
          AND i.amount_due > 0
          AND i.due_date = ANY(:targets)
          AND (i.last_reminder_sent_at IS NULL
               OR i.last_reminder_sent_at < now() - interval '24 hours')
        ORDER BY i.due_date, i.id
        LIMIT :limit
    """), {
        "targets": targets,
        "statuses": list(_AR_REMINDABLE_STATUSES),
        "limit": limit,
        **({"business_id": business_id} if business_id is not None else {}),
    })).mappings().all())


async def _due_ap_rows(
    session: AsyncSession,
    settings: Settings,
    *,
    business_id: UUID | None,
    limit: int | None,
) -> list[Any]:
    """The incoming bills a reminder run would flag, without flagging them."""
    limit = _max_per_run(settings) if limit is None else max(limit, 0)
    targets = _reminder_targets()
    return list((await session.execute(text(f"""
        SELECT e.id, e.business_id, e.extracted_vendor, e.extracted_amount,
               e.extracted_currency, e.extracted_due_date,
               gc.id AS conn_id, gc.gmail_address, gc.connected_by_profile_id,
               vb.bill_number, b.display_name AS business_name
        FROM amoeba.email_inbox_items e
        JOIN amoeba.gmail_connections gc ON gc.business_id = e.business_id AND gc.is_active = true
        LEFT JOIN amoeba.businesses b ON b.id = e.business_id
        LEFT JOIN amoeba.vendor_bills vb ON vb.id = e.draft_invoice_id AND vb.business_id = e.business_id
        WHERE e.status IN ('auto_drafted', 'approved')
          {_business_filter("e.business_id", business_id)}
          AND e.extracted_due_date = ANY(:targets)
          -- A drafted bill that is already settled is not a bill to chase.
          AND (vb.id IS NULL OR (vb.status <> ALL(:settled) AND vb.amount_due > 0))
          AND (e.last_reminder_sent_at IS NULL
               OR e.last_reminder_sent_at < now() - interval '24 hours')
        ORDER BY e.extracted_due_date, e.id
        LIMIT :limit
    """), {
        "targets": targets,
        "settled": list(_AP_SETTLED_BILL_STATUSES),
        "limit": limit,
        **({"business_id": business_id} if business_id is not None else {}),
    })).mappings().all())


#: Set by `recording_sent` for the length of one Run now, so the person who
#: pressed it is told who was emailed. A context variable rather than a new
#: return value: the scheduled run and Run now share one body
#: (`scheduled_work.send_gmail_reminders`), whose payload is counts by design
#: — it is summarised into a table every business can read, so recipients must
#: never be in it.
_sent_log: ContextVar[list[dict[str, Any]] | None] = ContextVar(
    "gmail_reminders_sent_log", default=None
)


@contextmanager
def recording_sent() -> Iterator[list[dict[str, Any]]]:
    """Collect every reminder sent in this context, as `reminder_item`s."""
    log: list[dict[str, Any]] = []
    token = _sent_log.set(log)
    try:
        yield log
    finally:
        _sent_log.reset(token)


def _note_sent(describe: Callable[[Any], dict[str, Any]], row: Any) -> None:
    # Built only when someone is listening: the scheduled run never asks, and
    # pays nothing for it.
    log = _sent_log.get()
    if log is not None:
        log.append(describe(row))


def _iso_date(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def preview_token(item_ids: Iterable[str]) -> str:
    """A digest of exactly which reminders a preview listed.

    Run now sends only when the list it would send now digests to the token
    the person was shown (`scheduled_job_settings.run_now`): an invoice that
    fell due, or was paid, between the preview and the confirm is a list they
    have not seen. Sorted, so the order the queries happen to return in does
    not matter.
    """
    joined = "\n".join(sorted(item_ids))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:32]


def _ar_item(row: Any) -> dict[str, Any]:
    """One invoice reminder, as the preview and the sent list both show it.

    Strings throughout: an amount is an exact decimal and must not become a
    float on its way to JSON. `item_id` is the kind and the invoice's id —
    stable between a preview and the confirm that follows it.
    """
    return {
        "item_id": f"ar:{row['id']}",
        "business_id": str(row["business_id"]),
        "business_name": row.get("business_name"),
        "kind": "ar",
        "document_number": row["invoice_number"],
        "recipient": row["customer_email"],
        # Sent from the business's connected mailbox, as the customer sees it.
        "sender": row["gmail_address"],
        "to_own_mailbox": False,
        "amount_due": str(row["amount_due"]),
        "currency": row["currency"],
        "due_date": _iso_date(row["due_date"]),
    }


def _ap_item(row: Any) -> dict[str, Any]:
    """One bill reminder. It goes to the business's own mailbox, not the vendor."""
    return {
        # The inbox item's id: the bill may not have been drafted yet.
        "item_id": f"ap:{row['id']}",
        "business_id": str(row["business_id"]),
        "business_name": row.get("business_name"),
        "kind": "ap",
        # The bill's number once the email became a draft bill; until then
        # there is no document number to show, and none is invented.
        "document_number": row.get("bill_number"),
        "recipient": row["gmail_address"],
        # From the mailbox to itself: a nudge to the owner, never to the vendor.
        "sender": row["gmail_address"],
        "to_own_mailbox": True,
        "amount_due": (
            str(row["extracted_amount"]) if row["extracted_amount"] is not None else None
        ),
        # The send says USD when the extraction found no currency; the preview
        # says what the email will say.
        "currency": row["extracted_currency"] or "USD",
        "due_date": _iso_date(row["extracted_due_date"]),
    }


async def send_ar_reminders(
    session: AsyncSession,
    settings: Settings,
    *,
    business_id: UUID | None = None,
    limit: int | None = None,
    after_each: Callable[[bool], Awaitable[None]] | None = None,
) -> ReminderOutcome:
    """Send payment reminders to customers for invoices due in 3 days or 1 day overdue.

    Reads under whatever tenant context the session carries, so it must be
    called with a business set (`send_all_reminders` does this per business).
    Called as the worker with no business set, RLS answers "no invoices" —
    which is how these reminders went unsent. `limit` is what is left of the
    run's cap; None means the whole cap.
    """
    today = date.today()
    limit = _max_per_run(settings) if limit is None else max(limit, 0)
    rows = await _due_ar_rows(session, settings, business_id=business_id, limit=limit)

    if limit and len(rows) == limit:
        logger.warning("gmail.reminders.ar-capped", extra={"limit": limit})

    sent = 0
    errors: list[str] = []
    for row in rows:
        try:
            token = await get_valid_access_token(
                session, settings, connection_id=row["conn_id"]
            )
            due_str = row["due_date"].strftime("%b %d, %Y") if row["due_date"] else "soon"
            is_overdue = bool(row["due_date"] and row["due_date"] < today)
            name = _header_safe(row["customer_name"] or "") or "there"
            number = _header_safe(row["invoice_number"] or "")
            money = f"{row['currency']} {row['amount_due']}"

            subject = (
                f"OVERDUE: Invoice {number} — {money}"
                if is_overdue
                else f"Reminder: Invoice {number} due {due_str}"
            )
            detail = (
                f"Invoice {number} for {money} was due on {due_str} and remains unpaid."
                if is_overdue
                else f"This is a reminder that invoice {number} for {money} is due on {due_str}."
            )
            body_text = (
                f"Hi {name},\n\n"
                f"{detail}\n\n"
                f"Please arrange payment at your earliest convenience.\n"
            )
            await send_email(
                access_token=token,
                to=row["customer_email"],
                from_address=row["gmail_address"],
                subject=subject,
                body_text=body_text,
                body_html=_paragraphs(
                    escape(f"Hi {name},"),
                    escape(detail),
                    "Please arrange payment at your earliest convenience.",
                ),
            )
            await session.execute(text("""
                UPDATE amoeba.invoices
                SET last_reminder_sent_at = now()
                WHERE business_id = :business_id AND id = :id
            """), {"business_id": row["business_id"], "id": row["id"]})
            await _record_reminder_audit(
                session,
                row,
                action_key="invoice.reminder_sent",
                resource_type="invoice",
                after_state={
                    "invoice_number": row["invoice_number"],
                    "amount_due": str(row["amount_due"]),
                    "currency": row["currency"],
                    "overdue": is_overdue,
                    "recipient": row["customer_email"],
                },
            )
            sent += 1
        except Exception as exc:
            logger.warning(
                "gmail.reminders.ar-failed",
                extra={"invoice_id": str(row["id"])},
                exc_info=True,
            )
            errors.append(f"invoice {row['id']}: {exc}")
            if after_each is not None:
                await after_each(False)
            continue
        if after_each is not None:
            await after_each(True)
        # Listed only once its "sent" mark is committed: `after_each` is that
        # commit, and a reminder named in Run now's answer must be one the next
        # run cannot send again.
        _note_sent(_ar_item, row)

    return ReminderOutcome(sent=sent, errors=errors)


async def send_ap_reminders(
    session: AsyncSession,
    settings: Settings,
    *,
    business_id: UUID | None = None,
    limit: int | None = None,
    after_each: Callable[[bool], Awaitable[None]] | None = None,
) -> ReminderOutcome:
    """Send bill-due reminders to the connected Gmail address for incoming AP items.

    Like `send_ar_reminders`, called with a business set. As the worker with no
    business, the inbox rows are visible (0036 opens them to the worker) but
    the bills they became are not, so a paid bill still read as unpaid.
    """
    today = date.today()
    limit = _max_per_run(settings) if limit is None else max(limit, 0)
    rows = await _due_ap_rows(session, settings, business_id=business_id, limit=limit)

    if limit and len(rows) == limit:
        logger.warning("gmail.reminders.ap-capped", extra={"limit": limit})

    sent = 0
    errors: list[str] = []
    for row in rows:
        try:
            token = await get_valid_access_token(
                session, settings, connection_id=row["conn_id"]
            )
            due_str = (
                row["extracted_due_date"].strftime("%b %d, %Y")
                if row["extracted_due_date"]
                else "soon"
            )
            is_overdue = bool(
                row["extracted_due_date"] and row["extracted_due_date"] < today
            )
            # Model output, derived from an email a stranger wrote. Stripped for
            # the header, escaped again for the body.
            vendor = _header_safe(row["extracted_vendor"] or "") or "a vendor"
            amount = (
                f"{row['extracted_currency'] or 'USD'} {row['extracted_amount']}"
                if row["extracted_amount"] is not None
                else "an amount"
            )

            subject = (
                f"OVERDUE bill from {vendor} — {amount}"
                if is_overdue
                else f"Bill due soon: {vendor} — {amount} on {due_str}"
            )
            detail = (
                f"Heads up — a bill from {vendor} for {amount} was due on "
                f"{due_str} and appears unpaid."
                if is_overdue
                else f"Heads up — a bill from {vendor} for {amount} is due on {due_str}."
            )
            body_text = f"{detail}\n\nReview it in Amoeba Finance > Inbox.\n"
            await send_email(
                access_token=token,
                to=row["gmail_address"],
                from_address=row["gmail_address"],
                subject=subject,
                body_text=body_text,
                body_html=_paragraphs(
                    escape(detail),
                    "Review it in Amoeba Finance &gt; Inbox.",
                ),
            )
            await session.execute(text("""
                UPDATE amoeba.email_inbox_items
                SET last_reminder_sent_at = now()
                WHERE business_id = :business_id AND id = :id
            """), {"business_id": row["business_id"], "id": row["id"]})
            await _record_reminder_audit(
                session,
                row,
                action_key="vendor_bill.reminder_sent",
                resource_type="email_inbox_item",
                after_state={
                    "vendor": row["extracted_vendor"],
                    "amount": (
                        str(row["extracted_amount"])
                        if row["extracted_amount"] is not None
                        else None
                    ),
                    "currency": row["extracted_currency"],
                    "overdue": is_overdue,
                },
            )
            sent += 1
        except Exception as exc:
            logger.warning(
                "gmail.reminders.ap-failed",
                extra={"inbox_item_id": str(row["id"])},
                exc_info=True,
            )
            errors.append(f"inbox item {row['id']}: {exc}")
            if after_each is not None:
                await after_each(False)
            continue
        if after_each is not None:
            await after_each(True)
        # Listed only once its "sent" mark is committed: `after_each` is that
        # commit, and a reminder named in Run now's answer must be one the next
        # run cannot send again.
        _note_sent(_ap_item, row)

    return ReminderOutcome(sent=sent, errors=errors)


# ── The scheduled run, business by business ───────────────────────────────────


async def reminder_businesses(session: AsyncSession) -> list[UUID]:
    """Businesses that could send reminders: live, with an active mailbox.

    Ids and nothing else, from a SECURITY DEFINER function (0056) executable
    only by `amoeba_worker`. The caller must already be in the worker context.
    """
    return list((await session.execute(text(
        "SELECT business_id FROM amoeba.gmail_reminder_businesses()"
    ))).scalars().all())


async def send_all_reminders(
    session: AsyncSession, settings: Settings
) -> tuple[ReminderOutcome, ReminderOutcome]:
    """The scheduler's reminder run: every business, each under its own context.

    Discovery runs as `amoeba_worker`; each business's reminders are then read,
    sent and marked as `amoeba_app` with that business set, and committed on
    their own — so what one business sent is recorded even if the next one
    fails, and one business's failure never stops the others. The per-run cap
    (`_max_per_run`) is shared across businesses, separately for AR and AP, as
    it was when this was a single query.

    Owns the session's transactions: it commits after discovery and after
    every business.
    """
    # Imported here: the API layer imports the service layer, not the reverse.
    from amoeba_api.api.dependencies import establish_tenant_context, establish_worker_context

    await establish_worker_context(session)
    business_ids = await reminder_businesses(session)
    await session.commit()

    cap = _max_per_run(settings)
    ar_left, ap_left = cap, cap
    ar_sent = ap_sent = 0
    ar_errors: list[str] = []
    ap_errors: list[str] = []
    for business_id in business_ids:
        if ar_left <= 0 and ap_left <= 0:
            logger.warning("gmail.reminders.capped", extra={"limit": cap})
            break
        # An email cannot be unsent, so each one's "sent" mark is committed the
        # moment it goes out. Committing the business as a whole would let a
        # later failure roll back marks for mail already delivered, and the
        # next run would send it again. A failed row is rolled back on its own,
        # so it cannot poison the transaction for the rows after it.
        async def after_each(ok: bool, business_id: UUID = business_id) -> None:
            if ok:
                await session.commit()
            else:
                await session.rollback()
            await establish_tenant_context(session, business_id)

        try:
            await establish_tenant_context(session, business_id)
            if not await business_automation.enabled(
                session, business_id=business_id, key=business_automation.AUTO_REMINDERS
            ):
                # Switched off for this business: a person sends its reminders.
                await session.commit()
                continue
            ar = (
                await send_ar_reminders(
                    session, settings, business_id=business_id, limit=ar_left, after_each=after_each
                )
                if ar_left > 0
                else ReminderOutcome(sent=0, errors=[])
            )
            ap = (
                await send_ap_reminders(
                    session, settings, business_id=business_id, limit=ap_left, after_each=after_each
                )
                if ap_left > 0
                else ReminderOutcome(sent=0, errors=[])
            )
            await session.commit()
        except Exception as exc:  # noqa: BLE001 - one business never stops the run
            await session.rollback()
            logger.warning(
                "gmail.reminders.business-failed",
                extra={"business_id": str(business_id)},
                exc_info=True,
            )
            ar_errors.append(f"business {business_id}: {type(exc).__name__}")
            continue
        ar_sent += ar.sent
        ap_sent += ap.sent
        ar_errors.extend(ar.errors)
        ap_errors.extend(ap.errors)
        # Attempts count against the cap, failures included: the cap bounds how
        # many people one run can try to mail.
        ar_left -= ar.sent + len(ar.errors)
        ap_left -= ap.sent + len(ap.errors)

    return (
        ReminderOutcome(sent=ar_sent, errors=ar_errors),
        ReminderOutcome(sent=ap_sent, errors=ap_errors),
    )


async def preview_all_reminders(
    session: AsyncSession, settings: Settings
) -> list[dict[str, Any]]:
    """Who the reminder run would email right now, and nothing else.

    Run now on payment reminders answers with this first, because an email
    cannot be unsent and the first run of a job that has never run goes to
    real customers. Discovered exactly as `send_all_reminders` discovers it —
    the same businesses, the same `auto_reminders` switch, the same queries
    (`_due_ar_rows`/`_due_ap_rows`), the same shared per-run cap — so the list
    is the run, minus the sending.

    Reads only: no email, no `last_reminder_sent_at`, no audit event, and no
    commit. It does change the session's role and tenant context, and rolls
    back after a business that fails to read, so give it a session of its own
    and roll that back afterwards.

    Every business's reminders are listed. The caller holds the install-wide
    `deployment.configure`, the same person who can switch this job on and so
    send every one of these; showing them what that would do is the point.
    """
    from amoeba_api.api.dependencies import establish_tenant_context, establish_worker_context

    await establish_worker_context(session)
    business_ids = await reminder_businesses(session)

    cap = _max_per_run(settings)
    ar_left, ap_left = cap, cap
    found: list[dict[str, Any]] = []
    for business_id in business_ids:
        if ar_left <= 0 and ap_left <= 0:
            break
        try:
            await establish_tenant_context(session, business_id)
            if not await business_automation.enabled(
                session, business_id=business_id, key=business_automation.AUTO_REMINDERS
            ):
                continue
            ar = (
                await _due_ar_rows(session, settings, business_id=business_id, limit=ar_left)
                if ar_left > 0
                else []
            )
            ap = (
                await _due_ap_rows(session, settings, business_id=business_id, limit=ap_left)
                if ap_left > 0
                else []
            )
        except Exception:  # noqa: BLE001 - as in the run: one business never stops the rest
            await session.rollback()
            logger.warning(
                "gmail.reminders.preview-business-failed",
                extra={"business_id": str(business_id)},
                exc_info=True,
            )
            continue
        found.extend(_ar_item(row) for row in ar)
        found.extend(_ap_item(row) for row in ap)
        ar_left -= len(ar)
        ap_left -= len(ap)
    return found
