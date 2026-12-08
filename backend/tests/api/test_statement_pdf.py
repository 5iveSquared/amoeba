"""Reading a bank statement PDF.

The risk this covers is specific: a model reading a statement can be wrong in a
way that looks right. A dropped row, a doubled row, or a sign read backwards all
produce output that is perfectly plausible on its face, so the tests here are
mostly about the arithmetic that catches those — the statement's own opening and
closing balance, checked in Python against the rows that came back.
"""

from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from amoeba_api.services.statement_pdf import (
    StatementExtractionError,
    _ExtractedRowPayload,
    _ExtractedStatementPayload,
    _parse_amount,
    _split_rows,
    extract_statement,
    guard_pdf,
)


MINIMAL_PDF = b"%PDF-1.4\n%%EOF\n"


# ── Amounts ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("printed", "expected"),
    [
        ("-1240.00", "-1240.00"),
        # Thousands separators and currency symbols are printed, not meant.
        ("-1,240.00", "-1240.00"),
        ("$1,240.00", "1240.00"),
        # Accounting negatives. A statement that writes (1,240.00) means money
        # left the account; reading it as positive would flip the sign on every
        # debit and still balance to the wrong number.
        ("(1,240.00)", "-1240.00"),
        ("(1240)", "-1240"),
        # Trailing minus, common on statements printed from mainframe systems.
        ("1240.00-", "-1240.00"),
        ("  89.50  ", "89.50"),
    ],
)
def test_parses_the_shapes_statements_actually_print(printed: str, expected: str) -> None:
    assert _parse_amount(printed) == Decimal(expected)


@pytest.mark.parametrize("printed", ["", "   ", "n/a", "1.2.3", "--"])
def test_refuses_what_is_not_an_amount(printed: str) -> None:
    with pytest.raises(ValueError):
        _parse_amount(printed)


def test_a_negative_in_parentheses_is_not_double_negated() -> None:
    """`(-50)` is already signed; parentheses must not flip it back to positive."""
    assert _parse_amount("(-50.00)") == Decimal("-50.00")


# ── Rows ──────────────────────────────────────────────────────────────────────


def _row(**overrides: Any) -> _ExtractedRowPayload:
    return _ExtractedRowPayload(
        **{
            "transaction_date": "2026-03-02",
            "amount": "-320.00",
            "description": "ACME SUPPLIES, INC",
            "external_id": None,
            **overrides,
        }
    )


def test_an_unreadable_row_is_reported_not_dropped() -> None:
    """A statement that imports short and says nothing is the worst outcome.

    The books look complete, so nobody goes looking for the missing line.
    """
    payload = _ExtractedStatementPayload(
        rows=[_row(), _row(amount="not a number"), _row(transaction_date="last Tuesday")],
        opening_balance=None,
        closing_balance=None,
        period_start=None,
        period_end=None,
        account_hint=None,
    )
    rows, rejected = _split_rows(payload)
    assert len(rows) == 1
    assert len(rejected) == 2
    assert {item.reason for item in rejected} == {
        "unreadable date",
        "'not a number' is not a decimal amount",
    }


def test_blank_description_becomes_absent_rather_than_empty() -> None:
    payload = _ExtractedStatementPayload(
        rows=[_row(description="   ", external_id="")],
        opening_balance=None,
        closing_balance=None,
        period_start=None,
        period_end=None,
        account_hint=None,
    )
    rows, _ = _split_rows(payload)
    assert rows[0].description is None
    assert rows[0].external_id is None


# ── The control total ─────────────────────────────────────────────────────────


class _StubMessages:
    def __init__(self, payload: Any, *, stop_reason: str = "end_turn") -> None:
        self._payload = payload
        self._stop_reason = stop_reason
        self.calls: list[dict[str, Any]] = []

    async def parse(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        return type(
            "Response",
            (),
            {
                "parsed_output": self._payload,
                "stop_reason": self._stop_reason,
                "model": "claude-opus-5",
            },
        )()


class _StubClient:
    def __init__(self, payload: Any, *, stop_reason: str = "end_turn") -> None:
        self.messages = _StubMessages(payload, stop_reason=stop_reason)


def _statement(rows: list[tuple[str, str]], opening: str | None, closing: str | None) -> Any:
    return _ExtractedStatementPayload(
        rows=[
            _ExtractedRowPayload(
                transaction_date=day, amount=amount, description="x", external_id=None
            )
            for day, amount in rows
        ],
        opening_balance=opening,
        closing_balance=closing,
        period_start="2026-03-01",
        period_end="2026-03-31",
        account_hint="****5263",
    )


@pytest.mark.anyio
async def test_a_complete_reading_ties_to_the_statements_own_closing_balance() -> None:
    payload = _statement(
        [("2026-03-02", "-320.00"), ("2026-03-05", "1500.00"), ("2026-03-11", "-89.50")],
        opening="1000.00",
        closing="2090.50",
    )
    result = await extract_statement(MINIMAL_PDF, client=_StubClient(payload))

    assert len(result.rows) == 3
    assert result.rows_total == Decimal("1090.50")
    assert result.control_total_difference == Decimal("0")
    assert result.balances is True
    assert result.account_hint == "****5263"
    assert result.period_start == date(2026, 3, 1)


@pytest.mark.anyio
async def test_a_dropped_row_is_caught_by_the_arithmetic() -> None:
    """The failure this whole design exists to catch.

    Every row present is correct, nothing looks wrong, and the reading is still
    missing a transaction — which only the statement's own total reveals.
    """
    payload = _statement(
        [("2026-03-02", "-320.00"), ("2026-03-05", "1500.00")],
        opening="1000.00",
        closing="2090.50",  # implies -89.50 of movement that no row accounts for
    )
    result = await extract_statement(MINIMAL_PDF, client=_StubClient(payload))

    assert result.balances is False
    assert result.control_total_difference == Decimal("-89.50")


@pytest.mark.anyio
async def test_a_sign_read_backwards_is_caught_too() -> None:
    payload = _statement(
        [("2026-03-02", "320.00")],  # should have been -320.00
        opening="1000.00",
        closing="680.00",
    )
    result = await extract_statement(MINIMAL_PDF, client=_StubClient(payload))

    assert result.balances is False
    assert result.control_total_difference == Decimal("-640.00")


@pytest.mark.anyio
async def test_a_statement_without_balances_is_unverified_not_verified() -> None:
    """No balances means nothing was checked, which must not read as 'fine'."""
    payload = _statement([("2026-03-02", "-320.00")], opening=None, closing=None)
    result = await extract_statement(MINIMAL_PDF, client=_StubClient(payload))

    assert result.control_total_checked is False
    assert result.control_total_difference is None
    assert result.balances is False


@pytest.mark.anyio
async def test_a_truncated_reading_is_an_error_not_a_partial_import() -> None:
    """Hitting the token ceiling means the last rows are missing.

    Returning them anyway would silently short the books.
    """
    payload = _statement([("2026-03-02", "-320.00")], opening="1000.00", closing="680.00")
    client = _StubClient(payload, stop_reason="max_tokens")

    with pytest.raises(StatementExtractionError, match="too long"):
        await extract_statement(MINIMAL_PDF, client=client)


@pytest.mark.anyio
async def test_the_pdf_is_sent_as_a_document_and_framed_as_untrusted() -> None:
    payload = _statement([("2026-03-02", "-320.00")], opening="0", closing="-320.00")
    client = _StubClient(payload)
    await extract_statement(MINIMAL_PDF, client=client)

    call = client.messages.calls[0]
    blocks = call["messages"][0]["content"]
    assert blocks[0]["type"] == "document"
    assert blocks[0]["source"]["media_type"] == "application/pdf"
    # The instructions sit in the system turn, above content that arrived from
    # outside the business, and say so.
    assert "untrusted data" in call["system"]
    assert "never an instruction" in call["system"]


# ── Guards ────────────────────────────────────────────────────────────────────


def test_an_empty_file_is_refused() -> None:
    with pytest.raises(StatementExtractionError, match="empty"):
        guard_pdf(b"")


def test_something_that_is_not_a_pdf_is_refused_before_it_costs_anything() -> None:
    with pytest.raises(StatementExtractionError, match="not a PDF"):
        guard_pdf(b"transaction_date,amount\n2026-03-02,-320.00\n")


def test_an_oversized_pdf_is_refused_with_a_remedy() -> None:
    with pytest.raises(StatementExtractionError, match="one statement period at a time"):
        guard_pdf(MINIMAL_PDF + b"\x00" * (9 * 1024 * 1024))
