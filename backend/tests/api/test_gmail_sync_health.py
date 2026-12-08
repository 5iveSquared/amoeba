"""Gmail inbox sync: telling the truth about it, and draining a backlog.

The incident these tests are written against had nothing wrong with the
connection. A business's Gmail was `active`, its token had refreshed that
morning, and every screen in Amoeba said so. What no screen said was that
`inbox_synced_through` was forty days old, that 237 inbox messages were sitting
behind it, that `pubsub_watch_expiry` was NULL so no push watch had ever been
registered, and that nothing was polling either — so the only trigger Gmail
sync had was a person pressing Scan, and nothing invited them to.

Two properties are proved separately here:

* **Staleness is reported.** `sync_health` turns the row and the deployment's
  settings into the numbers the UI needs, including Gmail's own estimate of the
  backlog, and it never raises: reporting state must not fail with the state.
* **A scan is bounded and resumable.** One call reads a fixed number of
  messages, oldest first, and moves the watermark over exactly what it read —
  never over a message Gmail would not hand over or the model never saw. A
  237-message backlog therefore drains over several presses instead of timing
  out on one.

No test here reaches the network or the Anthropic API: Gmail is an
`httpx.MockTransport` and the model is `_FakeAnthropic`.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

from amoeba_api.core.errors import ApplicationError
from amoeba_api.services import gmail_classifier


async def _no_wait(_seconds: float) -> None:
    """Backoff without the waiting: the retry is the behaviour under test."""
    return None

BUSINESS_ID = UUID("00000000-0000-0000-0000-0000000000b1")
CONNECTION_ID = UUID("00000000-0000-0000-0000-0000000000c1")
TOPIC = "projects/amoeba/topics/gmail"

#: The incident's own numbers, so a regression reads like the bug report.
BACKLOG = 237
DAYS_BEHIND = 40

_BILL_RESPONSE = json.dumps(
    {
        "classification": "bill",
        "confidence": 0.93,
        "vendor": "Acme Supplies",
        "amount": 250.00,
        "currency": "USD",
        "due_date": None,
    }
)
_NOT_SIGNIFICANT = json.dumps({"classification": None})


def _settings(test_settings, *, topic: str = TOPIC):
    return test_settings.model_copy(update={"google_pubsub_topic": topic})


# ── Gmail, as a mock transport ────────────────────────────────────────────────


class _Mailbox:
    """A fake Gmail inbox: `count` messages, oldest first, two hours apart.

    Serves `messages.list` (paged, `after:` honoured) and `messages.get`, and
    records every id it was asked for so a test can assert *which* messages a
    bounded scan chose to read.
    """

    def __init__(
        self,
        count: int,
        *,
        newest: datetime,
        step: timedelta = timedelta(hours=2),
        bill_every: int = 10,
        unavailable: frozenset[str] = frozenset(),
    ) -> None:
        self.unavailable = unavailable
        self.fetched: list[str] = []
        self.listed: list[dict] = []
        # Whole seconds. `internalDate` is milliseconds, so a timestamp with
        # microseconds in it would not survive the round trip and every
        # watermark assertion would be off by a few hundred microseconds.
        newest = newest.replace(microsecond=0)
        # Oldest first, so index order is chronological order.
        self.messages: list[dict] = []
        for index in range(count):
            delivered = newest - step * (count - 1 - index)
            self.messages.append({
                "id": f"m{index:04d}",
                "internal_date": delivered,
                "is_bill": index % bill_every == 0,
            })
        self.by_id = {m["id"]: m for m in self.messages}

    def _payload(self, message: dict) -> dict:
        subject = "Invoice 4471" if message["is_bill"] else "Weekly newsletter"
        return {
            "id": message["id"],
            # Milliseconds since the epoch, as a string — Gmail's own shape.
            "internalDate": str(int(message["internal_date"].timestamp() * 1000)),
            "snippet": subject,
            "payload": {
                "headers": [
                    {"name": "From", "value": "Billing <billing@supplier.test>"},
                    {"name": "Subject", "value": subject},
                    {
                        "name": "Date",
                        # Deliberately a lie, and deliberately in the future: the
                        # sender writes this header, and nothing that moves the
                        # watermark may read it.
                        "value": "Tue, 1 Jan 2030 00:00:00 +0000",
                    },
                ],
                "mimeType": "text/plain",
                "body": {},
            },
        }

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/messages"):
            params = dict(request.url.params)
            self.listed.append(params)
            after = int(params["q"].removeprefix("after:"))
            cutoff = datetime.fromtimestamp(after, tz=UTC)
            # Newest first, exactly as Gmail lists, and `after:` is inclusive.
            matching = [
                m["id"]
                for m in reversed(self.messages)
                if m["internal_date"] >= cutoff
            ]
            page_size = int(params.get("maxResults", 100))
            start = int(params.get("pageToken", "0"))
            page = matching[start : start + page_size]
            body: dict[str, Any] = {
                "messages": [{"id": mid} for mid in page],
                "resultSizeEstimate": len(matching),
            }
            if start + page_size < len(matching):
                body["nextPageToken"] = str(start + page_size)
            return httpx.Response(200, json=body)

        message_id = path.rsplit("/", 1)[-1]
        self.fetched.append(message_id)
        if message_id in self.unavailable:
            # Gmail declining to hand a message over. `_load_message` reads the
            # status rather than raising, so this is the quiet failure mode.
            return httpx.Response(404, json={"error": {"message": "not found"}})
        return httpx.Response(200, json=self._payload(self.by_id[message_id]))


# ── Anthropic, as a fake client ───────────────────────────────────────────────


class _FakeAnthropic:
    """Answers from the fenced subject alone. Never touches the network.

    `unreachable` names subjects the call itself fails on, which is the state a
    bounded scan has to treat differently from "read, and not a bill": a
    message the model never saw has not been read.
    """

    def __init__(self, *, unreachable: frozenset[str] = frozenset()) -> None:
        self.unreachable = unreachable
        self.prompts: list[str] = []
        self.messages = SimpleNamespace(create=self._create)

    async def _create(self, **kwargs: Any) -> Any:
        user = kwargs["messages"][0]["content"]
        self.prompts.append(user)
        for fragment in self.unreachable:
            if fragment in user:
                raise RuntimeError("anthropic is unreachable")
        reply = _BILL_RESPONSE if "Invoice" in user else _NOT_SIGNIFICANT
        return SimpleNamespace(content=[SimpleNamespace(text=reply)], usage=None)


# ── The session the scan writes through ───────────────────────────────────────


class _ScanSession:
    """Routes the scan's statements by SQL fragment and remembers the writes.

    Rows it has been told to insert are reported back by the phase-one lookup,
    so running two scans against one instance behaves the way two presses of
    Scan behave against a database.
    """

    def __init__(self, *, watermark: datetime | None = None) -> None:
        self.watermark = watermark
        self.rows: dict[str, dict] = {}
        self.watermark_writes: list[datetime] = []
        self.statements: list[str] = []

    async def execute(self, statement: Any, parameters: dict | None = None) -> Any:
        sql = str(statement)
        params = dict(parameters or {})
        self.statements.append(sql)

        if "SELECT inbox_synced_through" in sql:
            return SimpleNamespace(scalar_one_or_none=lambda: self.watermark)

        if "FROM amoeba.email_inbox_items" in sql and sql.strip().startswith("SELECT"):
            row = self.rows.get(params["mid"])
            return SimpleNamespace(
                mappings=lambda: SimpleNamespace(one_or_none=lambda: row)
            )

        if "INSERT INTO amoeba.gmail_sender_trust" in sql:
            trust = {"approve_count": 0, "dismiss_count": 0, "is_trusted": False}
            return SimpleNamespace(mappings=lambda: SimpleNamespace(one=lambda: trust))

        if "INSERT INTO amoeba.email_inbox_items" in sql:
            self.rows[params["mid"]] = {
                "id": uuid4(),
                "extracted_amount": params["amount"],
                "status": params["status"],
                "recently_classified": True,
            }
            return SimpleNamespace()

        if "SET inbox_synced_through" in sql:
            self.watermark = params["through"]
            self.watermark_writes.append(params["through"])
            return SimpleNamespace()

        return SimpleNamespace(scalar_one_or_none=lambda: None)

    async def commit(self) -> None:
        pass


@pytest.fixture()
def gmail(monkeypatch: pytest.MonkeyPatch):
    """Everything the scan talks to, replaced. Nothing leaves the box.

    Returns a factory: `gmail(count=237)` builds the mailbox, wires the
    transport, the token, the model and the run recorder, and hands back the
    `_Mailbox` and the `_FakeAnthropic` so a test can assert on both.
    """
    real_client = httpx.AsyncClient

    def _install(
        count: int = 3,
        *,
        newest: datetime | None = None,
        unavailable: frozenset[str] = frozenset(),
        unreachable: frozenset[str] = frozenset(),
        bill_every: int = 10,
    ):
        mailbox = _Mailbox(
            count,
            newest=newest or datetime.now(UTC) - timedelta(minutes=5),
            unavailable=unavailable,
            bill_every=bill_every,
        )
        model = _FakeAnthropic(unreachable=unreachable)

        monkeypatch.setattr(
            gmail_classifier.httpx,
            "AsyncClient",
            lambda *a, **k: real_client(transport=httpx.MockTransport(mailbox.handler)),
        )

        async def _token(session, settings, *, connection_id):
            return "access-token"

        monkeypatch.setattr(gmail_classifier, "get_valid_access_token", _token)
        monkeypatch.setattr(
            gmail_classifier,
            "deployment_settings",
            SimpleNamespace(effective=_effective),
        )
        monkeypatch.setattr(
            gmail_classifier, "anthropic", SimpleNamespace(AsyncAnthropic=lambda **_k: model)
        )
        monkeypatch.setattr(gmail_classifier, "recorded_run", _recorded_run)
        return mailbox, model

    return _install


async def _effective(session, key: str, *, settings=None) -> str:
    return "sk-test-not-a-real-key"


@asynccontextmanager
async def _recorded_run(session, **_kwargs):
    """`recorded_run` without the `agent_runs` row or the budget check."""
    yield SimpleNamespace(step=lambda *a, **k: None)


async def _scan(session, settings, **kwargs):
    return await gmail_classifier.scan_inbox(
        session,
        settings,
        connection_id=CONNECTION_ID,
        business_id=BUSINESS_ID,
        **kwargs,
    )


# ── Staleness, as the UI receives it ──────────────────────────────────────────


@pytest.mark.anyio
async def test_a_forty_day_old_watermark_is_reported_as_stale(gmail, test_settings):
    """The incident, in one assertion block.

    Every number here was already in the database or one Gmail call away, and
    none of it reached the screen — so an empty bill list was the only evidence
    the user had, and "Amoeba is broken" was the only reading of it.
    """
    mailbox, _ = gmail(BACKLOG)
    watermark = datetime.now(UTC) - timedelta(days=DAYS_BEHIND)

    health = await gmail_classifier.sync_health(
        _ScanSession(),
        _settings(test_settings),
        connection={
            "id": CONNECTION_ID,
            "status": "active",
            "inbox_synced_through": watermark,
            "pubsub_watch_expiry": None,
        },
    )

    assert health["is_stale"] is True
    assert health["inbox_synced_through"] == watermark
    assert health["hours_behind"] == pytest.approx(DAYS_BEHIND * 24, abs=1)
    assert health["backlog_estimate"] == BACKLOG
    assert health["push_configured"] is True
    assert health["push_registered"] is False, "a NULL expiry is not a live watch"
    assert health["can_scan"] is True
    assert health["scan_limit"] == gmail_classifier._MAX_CLASSIFY_PER_SCAN


@pytest.mark.anyio
async def test_a_mailbox_read_an_hour_ago_is_not_stale_and_is_not_probed(
    gmail, test_settings
):
    """A healthy mailbox costs nothing to report, which is why this is quiet.

    The backlog probe is a Gmail call on every page load, so it is spent only
    where it changes what the user is told.
    """
    mailbox, _ = gmail(5)

    health = await gmail_classifier.sync_health(
        _ScanSession(),
        _settings(test_settings),
        connection={
            "id": CONNECTION_ID,
            "status": "active",
            "inbox_synced_through": datetime.now(UTC) - timedelta(hours=1),
            "pubsub_watch_expiry": datetime.now(UTC) + timedelta(days=5),
        },
    )

    assert health["is_stale"] is False
    assert health["push_registered"] is True
    assert health["backlog_estimate"] is None
    assert mailbox.listed == [], "a current mailbox must not cost a Gmail call"


@pytest.mark.anyio
async def test_a_mailbox_that_has_never_been_read_is_stale(gmail, test_settings):
    """Null is not "up to date". A connection made and never scanned has a
    bill list that is empty for a reason the user is entitled to know."""
    gmail(4)

    health = await gmail_classifier.sync_health(
        _ScanSession(),
        _settings(test_settings),
        connection={
            "id": CONNECTION_ID,
            "status": "active",
            "inbox_synced_through": None,
            "pubsub_watch_expiry": None,
        },
    )

    assert health["is_stale"] is True
    assert health["hours_behind"] is None
    assert health["inbox_synced_through"] is None


@pytest.mark.anyio
async def test_push_is_reported_unavailable_when_no_topic_is_configured(
    gmail, test_settings
):
    """The deployment, not the connection, is what is missing.

    With no `AMOEBA_GOOGLE_PUBSUB_TOPIC` there is nowhere for Gmail to push, so
    no watch can exist and polling is the only path. Reporting a live watch off
    a stale expiry would be worse than reporting none.
    """
    gmail(4)

    health = await gmail_classifier.sync_health(
        _ScanSession(),
        _settings(test_settings, topic=""),
        connection={
            "id": CONNECTION_ID,
            "status": "active",
            "inbox_synced_through": datetime.now(UTC) - timedelta(minutes=10),
            "pubsub_watch_expiry": datetime.now(UTC) + timedelta(days=5),
        },
    )

    assert health["push_configured"] is False
    assert health["push_registered"] is False, (
        "with no topic there is nothing for a watch to deliver to, whatever "
        "expiry is left in the row"
    )


@pytest.mark.anyio
async def test_a_lapsed_watch_is_not_a_registered_one(gmail, test_settings):
    """Seven days is the whole lifetime of a watch, so this is the usual state
    of one nothing has renewed."""
    gmail(4)

    health = await gmail_classifier.sync_health(
        _ScanSession(),
        _settings(test_settings),
        connection={
            "id": CONNECTION_ID,
            "status": "active",
            "inbox_synced_through": datetime.now(UTC) - timedelta(minutes=10),
            "pubsub_watch_expiry": datetime.now(UTC) - timedelta(hours=2),
        },
    )

    assert health["push_registered"] is False


@pytest.mark.anyio
async def test_a_failed_backlog_probe_leaves_the_estimate_unknown(
    monkeypatch, test_settings
):
    """Gmail refusing the probe must not turn a status read into a 500."""
    real_client = httpx.AsyncClient

    def _refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("gmail is unreachable")

    monkeypatch.setattr(
        gmail_classifier.httpx,
        "AsyncClient",
        lambda *a, **k: real_client(transport=httpx.MockTransport(_refuse)),
    )

    async def _token(session, settings, *, connection_id):
        return "access-token"

    monkeypatch.setattr(gmail_classifier, "get_valid_access_token", _token)

    health = await gmail_classifier.sync_health(
        _ScanSession(),
        _settings(test_settings),
        connection={
            "id": CONNECTION_ID,
            "status": "active",
            "inbox_synced_through": datetime.now(UTC) - timedelta(days=DAYS_BEHIND),
            "pubsub_watch_expiry": None,
        },
    )

    assert health["backlog_estimate"] is None
    assert health["is_stale"] is True, "the staleness is still known and still said"


@pytest.mark.anyio
async def test_a_connection_needing_reauth_is_not_probed_and_cannot_scan(
    gmail, test_settings
):
    """A dead grant has its own banner. Asking Google with it earns a 401."""
    mailbox, _ = gmail(BACKLOG)

    health = await gmail_classifier.sync_health(
        _ScanSession(),
        _settings(test_settings),
        connection={
            "id": CONNECTION_ID,
            "status": "needs_reauth",
            "inbox_synced_through": datetime.now(UTC) - timedelta(days=DAYS_BEHIND),
            "pubsub_watch_expiry": None,
        },
    )

    assert health["can_scan"] is False
    assert health["is_stale"] is False, (
        "an expired grant is reported as an expired grant, not as a stale sync "
        "the user could fix by pressing Scan"
    )
    assert mailbox.listed == []


# ── One scan of a 237-message backlog ─────────────────────────────────────────


@pytest.mark.anyio
async def test_a_scan_of_a_long_backlog_is_bounded_and_says_what_is_left(
    gmail, test_settings
):
    """237 messages at five in flight was a multi-minute request.

    The browser gave up before phase three ran, so nothing was written, the
    watermark never moved, and pressing Scan again repeated the same doomed
    work. A bounded run finishes and reports the rest.
    """
    mailbox, model = gmail(BACKLOG)
    session = _ScanSession(watermark=datetime.now(UTC) - timedelta(days=DAYS_BEHIND))

    outcome = await _scan(session, _settings(test_settings))

    limit = gmail_classifier._MAX_CLASSIFY_PER_SCAN
    assert outcome.classified == limit
    assert outcome.remaining == BACKLOG - limit
    assert outcome.complete is False
    assert len(mailbox.fetched) == limit, "the bound is on work, not just on reporting"
    assert len(model.prompts) == limit, "one model call per message read, and no more"


@pytest.mark.anyio
async def test_a_throttled_read_is_waited_out_rather_than_lost(
    gmail, test_settings, monkeypatch
):
    """Gmail answers a per-user rate limit with 403, not 429.

    Draining a backlog is exactly what trips it: four scans in a minute, fifty
    reads each, and Gmail starts refusing. Those refusals used to look like
    "could not read this message", so a scan burned its whole bound on nothing.
    A throttled read waits and comes back.
    """
    mailbox, model = gmail(10)
    throttled: dict[str, int] = {}
    original = mailbox.handler

    def throttle_once(request: httpx.Request) -> httpx.Response:
        message_id = request.url.path.rsplit("/", 1)[-1]
        if "/messages/" in str(request.url) and throttled.get(message_id, 0) < 1:
            throttled[message_id] = throttled.get(message_id, 0) + 1
            return httpx.Response(
                403,
                json={"error": {"errors": [{"reason": "userRateLimitExceeded"}]}},
            )
        return original(request)

    mailbox.handler = throttle_once
    # The waiting itself is not what is under test; the retry is.
    monkeypatch.setattr(gmail_classifier.asyncio, "sleep", _no_wait)
    session = _ScanSession(watermark=datetime.now(UTC) - timedelta(days=DAYS_BEHIND))

    outcome = await _scan(session, _settings(test_settings))

    assert outcome.classified == 10, "every message was read, despite the throttling"
    assert outcome.unread == 0


@pytest.mark.anyio
async def test_a_revoked_grant_is_not_retried(gmail, test_settings, monkeypatch):
    """A revoked grant is also 403 — and retrying it just hammers Google.

    The body is what separates them: throttling names a rate or quota, a
    revoked grant does not.
    """
    mailbox, _ = gmail(3)
    attempts: list[str] = []
    original = mailbox.handler

    def refuse(request: httpx.Request) -> httpx.Response:
        if "/messages/" in str(request.url):
            attempts.append(str(request.url))
            return httpx.Response(
                403,
                json={"error": {"errors": [{"reason": "insufficientPermissions"}]}},
            )
        return original(request)

    mailbox.handler = refuse
    monkeypatch.setattr(gmail_classifier.asyncio, "sleep", _no_wait)
    session = _ScanSession(watermark=datetime.now(UTC) - timedelta(days=DAYS_BEHIND))

    await _scan(session, _settings(test_settings))

    assert len(attempts) == 3, "one attempt per message, not one plus retries"


@pytest.mark.anyio
async def test_a_mailbox_still_throttled_says_so_instead_of_failing(
    gmail, test_settings, monkeypatch
):
    """This reached the browser as "Scan failed", which reads as a broken
    connection. Nothing is broken and nothing was lost: it is a wait."""
    mailbox, _ = gmail(10)
    original = mailbox.handler

    def always_throttle(request: httpx.Request) -> httpx.Response:
        if str(request.url.path).endswith("/messages"):
            return httpx.Response(
                403, json={"error": {"errors": [{"reason": "rateLimitExceeded"}]}}
            )
        return original(request)

    mailbox.handler = always_throttle
    monkeypatch.setattr(gmail_classifier.asyncio, "sleep", _no_wait)
    session = _ScanSession(watermark=datetime.now(UTC) - timedelta(days=DAYS_BEHIND))

    with pytest.raises(ApplicationError) as refused:
        await _scan(session, _settings(test_settings))

    assert refused.value.status_code == 429
    assert refused.value.problem_type == "gmail-rate-limited"
    assert "scan again" in refused.value.detail


@pytest.mark.anyio
async def test_a_bounded_scan_reads_the_oldest_messages_first(gmail, test_settings):
    """Order is what makes the bound resumable.

    Gmail lists newest first. Reading the newest fifty of a backlog leaves the
    watermark stuck behind the other 187 and the next press faces the same pile;
    reading the oldest fifty moves the mark forward every time.
    """
    mailbox, _ = gmail(BACKLOG)
    session = _ScanSession(watermark=datetime.now(UTC) - timedelta(days=DAYS_BEHIND))

    await _scan(session, _settings(test_settings))

    limit = gmail_classifier._MAX_CLASSIFY_PER_SCAN
    assert mailbox.fetched == [m["id"] for m in mailbox.messages[:limit]]


@pytest.mark.anyio
async def test_a_bounded_scan_moves_the_watermark_only_over_what_it_read(
    gmail, test_settings
):
    """The mark means "everything before this has been looked at".

    So a bounded run may move it to the last message it read and not one
    message further — and certainly not to `now`, which would bury the 187 it
    never opened.
    """
    mailbox, _ = gmail(BACKLOG)
    session = _ScanSession(watermark=datetime.now(UTC) - timedelta(days=DAYS_BEHIND))

    outcome = await _scan(session, _settings(test_settings))

    limit = gmail_classifier._MAX_CLASSIFY_PER_SCAN
    last_read = mailbox.messages[limit - 1]
    assert session.watermark_writes == [last_read["internal_date"]]
    assert outcome.synced_through == last_read["internal_date"]
    assert outcome.synced_through < mailbox.messages[limit]["internal_date"], (
        "the first unread message must still be after the mark"
    )


@pytest.mark.anyio
async def test_the_watermark_is_never_taken_from_the_date_header(gmail, test_settings):
    """`Date` is written by the sender; `internalDate` is written by Gmail.

    Every fake message here carries a `Date` of 2030, which is the whole point:
    one message with a forged header would otherwise push the mark past the
    entire backlog behind it and bury it for good.
    """
    mailbox, _ = gmail(BACKLOG)
    session = _ScanSession(watermark=datetime.now(UTC) - timedelta(days=DAYS_BEHIND))

    outcome = await _scan(session, _settings(test_settings))

    assert outcome.synced_through is not None
    assert outcome.synced_through < datetime.now(UTC) + timedelta(days=1)


@pytest.mark.anyio
async def test_a_backlog_drains_over_repeated_scans(gmail, test_settings):
    """What "scan again" has to actually accomplish.

    Each press reads the oldest batch, records rows for what it found, and
    leaves the mark where it read to. Nothing is skipped and nothing is read
    twice for no reason, so the pile shrinks to nothing in a handful of presses.
    """
    mailbox, _ = gmail(BACKLOG)
    session = _ScanSession(watermark=datetime.now(UTC) - timedelta(days=DAYS_BEHIND))

    presses = 0
    outcome = await _scan(session, _settings(test_settings))
    presses += 1
    while not outcome.complete and presses < 10:
        outcome = await _scan(session, _settings(test_settings))
        presses += 1

    assert outcome.complete is True
    assert presses <= 6, f"a 237-message backlog took {presses} scans to drain"
    assert set(mailbox.fetched) == set(mailbox.by_id), (
        "every message in the backlog must have been read by the end"
    )
    # The last run got through everything it listed, so the mark is the moment
    # it listed rather than any one message's delivery time.
    assert session.watermark > mailbox.messages[-1]["internal_date"]


@pytest.mark.anyio
async def test_a_complete_scan_records_the_moment_it_listed(gmail, test_settings):
    mailbox, _ = gmail(4)
    session = _ScanSession(watermark=datetime.now(UTC) - timedelta(days=2))

    outcome = await _scan(session, _settings(test_settings))

    assert outcome.complete is True
    assert outcome.remaining == 0
    assert outcome.synced_through is not None
    assert outcome.synced_through > mailbox.messages[-1]["internal_date"]


@pytest.mark.anyio
async def test_a_scan_with_nothing_new_is_one_list_call_and_no_model_calls(
    gmail, test_settings
):
    """Why polling can be cheap enough to run often."""
    mailbox, model = gmail(0)
    session = _ScanSession(watermark=datetime.now(UTC) - timedelta(hours=1))

    outcome = await _scan(session, _settings(test_settings))

    assert (outcome.found, outcome.classified, outcome.remaining) == (0, 0, 0)
    assert model.prompts == []
    assert mailbox.fetched == []
    assert len(session.watermark_writes) == 1


@pytest.mark.anyio
async def test_a_message_the_model_never_saw_holds_the_watermark(gmail, test_settings):
    """A model call that failed is not a message that was read.

    `_classify_email` returns None for a newsletter and for an unreachable
    model alike, and treating those the same is how an Anthropic outage would
    silently bury fifty bills. The run still reads the rest of its batch — the
    work is not wasted — but the mark stops at the last message that genuinely
    got an answer.
    """
    mailbox, _ = gmail(10, bill_every=1, unreachable=frozenset({"Invoice"}))
    session = _ScanSession(watermark=datetime.now(UTC) - timedelta(days=2))

    outcome = await _scan(session, _settings(test_settings))

    assert outcome.classified == 0
    assert outcome.unread == 10
    assert outcome.complete is False
    assert session.watermark_writes == [], "nothing was read, so nothing may be claimed"
    assert outcome.synced_through == session.watermark


@pytest.mark.anyio
async def test_one_unreadable_message_stops_the_mark_at_the_message_before_it(
    gmail, test_settings
):
    """Gmail declining one fetch must not cost that message its only chance.

    The scan reads on past it, so the rest of the batch is still classified and
    recorded; the watermark stops short so the next run comes back for it.
    """
    mailbox, _ = gmail(10, unavailable=frozenset({"m0003"}))
    session = _ScanSession(watermark=datetime.now(UTC) - timedelta(days=2))

    outcome = await _scan(session, _settings(test_settings))

    assert outcome.unread == 1
    assert outcome.complete is False
    assert len(mailbox.fetched) == 10, "the rest of the batch is still read"
    assert session.watermark_writes == [mailbox.messages[2]["internal_date"]], (
        "the mark may not pass the message Gmail would not hand over"
    )


@pytest.mark.anyio
async def test_a_scan_that_finds_bills_writes_them_and_counts_them(
    gmail, test_settings
):
    mailbox, _ = gmail(10, bill_every=5)
    session = _ScanSession(watermark=datetime.now(UTC) - timedelta(days=2))

    outcome = await _scan(session, _settings(test_settings))

    assert outcome.found == 2, "m0000 and m0005 are the bills"
    assert outcome.classified == 10, "every message was read; most were newsletters"
    assert sorted(session.rows) == ["m0000", "m0005"]
    assert all(row["status"] == "pending_review" for row in session.rows.values()), (
        "an untrusted sender's bill is never auto-drafted"
    )


@pytest.mark.anyio
async def test_the_scan_asks_gmail_only_for_inbox_mail_since_the_watermark(
    gmail, test_settings
):
    """The watermark, less the overlap, is what makes resuming cheap."""
    mailbox, _ = gmail(5)
    watermark = datetime.now(UTC) - timedelta(days=2)
    session = _ScanSession(watermark=watermark)

    await _scan(session, _settings(test_settings))

    assert mailbox.listed, "the scan must list, not guess"
    expected = watermark - timedelta(hours=gmail_classifier._WATERMARK_OVERLAP_HOURS)
    assert mailbox.listed[0]["q"] == f"after:{int(expected.timestamp())}"
    assert mailbox.listed[0]["labelIds"] == "INBOX"


@pytest.mark.anyio
async def test_untrusted_email_still_reaches_the_model_only_as_fenced_data(
    gmail, test_settings
):
    """A regression guard on the fence, from the scan's side of it.

    The bounded-scan rework rewrote the loop that builds these prompts, and the
    fence is the one property of this module that must survive every rewrite.
    """
    mailbox, model = gmail(1, bill_every=1)
    session = _ScanSession(watermark=datetime.now(UTC) - timedelta(days=2))

    await _scan(session, _settings(test_settings))

    assert model.prompts
    prompt = model.prompts[0]
    assert prompt.startswith("<email>")
    assert prompt.rstrip().endswith("</email>")
    assert "Invoice 4471" in prompt
