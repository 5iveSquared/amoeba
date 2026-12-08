import uuid

import psycopg2
import pytest


def _ledger_fixture(cursor):
    # Account types must come from the real vocabulary in
    # `services.accounting_types`. Migration 0040 added
    # `ledger_accounts_account_type_ck`, which rejects the invented 'asset'
    # this fixture used to seed; `asset_cash` is the taxonomy's cash account.
    business_id = uuid.uuid4()
    cursor.execute(
        """
        INSERT INTO amoeba.businesses (
            id, legal_name, display_name, slug, status
        )
        VALUES (%s, 'Ledger', 'Ledger', %s, 'active')
        """,
        (business_id, f"ledger-{business_id}"),
    )
    debit_account = uuid.uuid4()
    credit_account = uuid.uuid4()
    cursor.execute(
        """
        INSERT INTO amoeba.ledger_accounts (
            id, business_id, account_code, name, account_type, normal_balance
        )
        VALUES
            (%s, %s, '1000', 'Cash', 'asset_cash', 'debit'),
            (%s, %s, '4000', 'Revenue', 'income', 'credit')
        """,
        (debit_account, business_id, credit_account, business_id),
    )
    journal_id = uuid.uuid4()
    cursor.execute(
        """
        INSERT INTO amoeba.accounting_journals (
            id, business_id, journal_code, name, journal_type
        )
        VALUES (%s, %s, 'GEN', 'General', 'general')
        """,
        (journal_id, business_id),
    )
    entry_id = uuid.uuid4()
    cursor.execute(
        """
        INSERT INTO amoeba.journal_entries (
            id, business_id, journal_id, entry_number, entry_date, currency
        )
        VALUES (%s, %s, %s, %s, current_date, 'USD')
        """,
        (entry_id, business_id, journal_id, f"JE-{entry_id}"),
    )
    return business_id, entry_id, debit_account, credit_account


def test_unbalanced_journal_entry_cannot_post(clean_database):
    with clean_database:
        with clean_database.cursor() as cursor:
            business, entry, debit_account, _ = _ledger_fixture(cursor)
            cursor.execute(
                """
                INSERT INTO amoeba.journal_lines (
                    business_id, journal_entry_id, line_number,
                    ledger_account_id, debit, credit
                )
                VALUES (%s, %s, 1, %s, 100, 0)
                """,
                (business, entry, debit_account),
            )
            with pytest.raises(psycopg2.errors.CheckViolation):
                cursor.execute("SELECT amoeba.post_journal_entry(%s)", (entry,))


def test_balanced_entry_posts_and_lines_become_immutable(clean_database):
    with clean_database:
        with clean_database.cursor() as cursor:
            business, entry, debit_account, credit_account = _ledger_fixture(cursor)
            cursor.execute(
                """
                INSERT INTO amoeba.journal_lines (
                    business_id, journal_entry_id, line_number,
                    ledger_account_id, debit, credit
                )
                VALUES
                    (%s, %s, 1, %s, 100, 0),
                    (%s, %s, 2, %s, 0, 100)
                """,
                (
                    business,
                    entry,
                    debit_account,
                    business,
                    entry,
                    credit_account,
                ),
            )
            cursor.execute("SELECT amoeba.post_journal_entry(%s)", (entry,))
            cursor.execute(
                "SELECT status FROM amoeba.journal_entries WHERE id = %s",
                (entry,),
            )
            assert cursor.fetchone() == ("posted",)
            with pytest.raises(psycopg2.errors.RaiseException):
                cursor.execute(
                    """
                    UPDATE amoeba.journal_lines
                    SET debit = debit + 1
                    WHERE journal_entry_id = %s AND line_number = 1
                    """,
                    (entry,),
                )


def _post_balanced_entry(cursor):
    """Build and post a balanced two-line entry, returning its ids."""
    business, entry, debit_account, credit_account = _ledger_fixture(cursor)
    cursor.execute(
        """
        INSERT INTO amoeba.journal_lines (
            business_id, journal_entry_id, line_number,
            ledger_account_id, debit, credit
        )
        VALUES
            (%s, %s, 1, %s, 100, 0),
            (%s, %s, 2, %s, 0, 100)
        """,
        (business, entry, debit_account, business, entry, credit_account),
    )
    cursor.execute("SELECT amoeba.post_journal_entry(%s)", (entry,))
    return business, entry


@pytest.mark.parametrize(
    "mutation",
    [
        "UPDATE amoeba.journal_entries SET status = 'cancelled' WHERE id = %s",
        "UPDATE amoeba.journal_entries SET status = 'draft' WHERE id = %s",
        "UPDATE amoeba.journal_entries SET entry_date = current_date - 30 WHERE id = %s",
        "UPDATE amoeba.journal_entries SET description = 'rewritten' WHERE id = %s",
        "DELETE FROM amoeba.journal_entries WHERE id = %s",
    ],
)
def test_posted_journal_entry_is_never_mutated(clean_database, mutation):
    """A posted entry is append-only; undoing one means posting a reversal.

    `services/vendor_bills.reset_to_draft` used to run the first of these
    statements against the entry backing a posted bill. The database refuses
    every one of them, so that code path could not have worked at all.
    """
    with clean_database:
        with clean_database.cursor() as cursor:
            _, entry = _post_balanced_entry(cursor)

            # The raise aborts the transaction, so take a savepoint first and
            # roll back to it; otherwise the entry itself is gone and the
            # follow-up assertion cannot tell "refused" from "never existed".
            cursor.execute("SAVEPOINT before_mutation")
            with pytest.raises(psycopg2.errors.RaiseException):
                cursor.execute(mutation, (entry,))
            cursor.execute("ROLLBACK TO SAVEPOINT before_mutation")

            cursor.execute(
                "SELECT status FROM amoeba.journal_entries WHERE id = %s",
                (entry,),
            )
            assert cursor.fetchone() == ("posted",)


def test_a_reversal_is_the_supported_way_to_undo_a_posting(clean_database):
    """The shape `_post_reversing_entry` writes: a new balanced entry that
    points back at the original via `reversal_of_entry_id`, leaving the
    original posted and the ledger netting to zero."""
    with clean_database:
        with clean_database.cursor() as cursor:
            business, original = _post_balanced_entry(cursor)

            cursor.execute(
                "SELECT journal_id, currency FROM amoeba.journal_entries WHERE id = %s",
                (original,),
            )
            journal_id, currency = cursor.fetchone()
            cursor.execute(
                """
                SELECT ledger_account_id, debit, credit
                FROM amoeba.journal_lines
                WHERE journal_entry_id = %s ORDER BY line_number
                """,
                (original,),
            )
            original_lines = cursor.fetchall()

            reversal = uuid.uuid4()
            cursor.execute(
                """
                INSERT INTO amoeba.journal_entries (
                    id, business_id, journal_id, entry_number, entry_date,
                    status, currency, reversal_of_entry_id
                )
                VALUES (%s, %s, %s, %s, current_date, 'draft', %s, %s)
                """,
                (reversal, business, journal_id, f"JE-{reversal}", currency, original),
            )
            for line_number, (account_id, debit, credit) in enumerate(original_lines, start=1):
                cursor.execute(
                    """
                    INSERT INTO amoeba.journal_lines (
                        business_id, journal_entry_id, line_number,
                        ledger_account_id, debit, credit
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (business, reversal, line_number, account_id, credit, debit),
                )
            # Mirroring a balanced entry yields a balanced entry, so the
            # posting guard accepts it.
            cursor.execute("SELECT amoeba.post_journal_entry(%s)", (reversal,))

            cursor.execute(
                """
                SELECT COALESCE(SUM(jl.debit), 0) - COALESCE(SUM(jl.credit), 0)
                FROM amoeba.journal_lines jl
                JOIN amoeba.journal_entries je ON je.id = jl.journal_entry_id
                WHERE jl.business_id = %s AND je.status = 'posted'
                """,
                (business,),
            )
            assert cursor.fetchone()[0] == 0

            cursor.execute(
                "SELECT status FROM amoeba.journal_entries WHERE id = %s",
                (original,),
            )
            assert cursor.fetchone() == ("posted",)
