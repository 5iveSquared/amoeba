import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import {
  StatementImport,
  type StatementImportProps,
  type StatementImportResult
} from "@/components/accounting/StatementImport";

/** A signed-amount export: one column carries the direction. */
const SIGNED_CSV: string[][] = [
  ["Posted Date", "Description", "Amount", "Running Balance"],
  ["03/04/2026", "ACME SUPPLY CO", "-1234.56", "8765.44"],
  ["03/05/2026", "CUSTOMER PAYMENT", "2000.00", "10765.44"],
  ["03/06/2026", "MONTHLY FEE", "-12.00", "10753.44"]
];

/** A two-column export: direction lives in which column is filled. */
const SPLIT_CSV: string[][] = [
  ["Date", "Details", "Withdrawal", "Deposit"],
  ["2026-03-04", "ACME SUPPLY CO", "1,234.56", ""],
  ["2026-03-05", "CUSTOMER PAYMENT", "", "2,000.00"]
];

function renderImport(overrides: Partial<StatementImportProps> = {}) {
  const onFileSelected = vi.fn();
  const onImport = vi.fn();
  const props: StatementImportProps = {
    accountName: "Operating checking",
    parsedRows: SIGNED_CSV,
    onFileSelected,
    onImport,
    ...overrides
  };
  const view = render(<StatementImport {...props} />);
  return { ...view, onFileSelected, onImport };
}

function previewRows() {
  // The first table on the screen is the preview; the duplicate report has
  // its own further down.
  const table = screen.getAllByRole("table")[0];
  return within(table).getAllByRole("row").slice(1);
}

describe("StatementImport", () => {
  it("hands the chosen file straight back without parsing it", () => {
    const { onFileSelected } = renderImport({ parsedRows: [] });
    const file = new File(["Date,Amount\n"], "march.csv", { type: "text/csv" });

    fireEvent.change(screen.getByLabelText(/Statement file/i), { target: { files: [file] } });

    expect(onFileSelected).toHaveBeenCalledWith(file);
  });

  it("waits for a file before offering a mapping", () => {
    renderImport({ parsedRows: [] });

    expect(screen.getByText("No file chosen yet")).toBeInTheDocument();
    expect(screen.queryByLabelText(/Date column/i)).not.toBeInTheDocument();
  });

  it("guesses the date column from an obvious header", () => {
    renderImport();

    // "Posted Date" is column 1 of 4.
    expect(screen.getByLabelText(/Date column/i)).toHaveValue("0");
    expect(screen.getByLabelText(/Description column/i)).toHaveValue("1");
    expect(screen.getByLabelText(/Amount column/i)).toHaveValue("2");
  });

  it("switches to money-out / money-in when the bank splits the columns", () => {
    renderImport({ parsedRows: SPLIT_CSV });

    expect(screen.getByLabelText(/Money out \(debit\) column/i)).toHaveValue("2");
    expect(screen.getByLabelText(/Money in \(credit\) column/i)).toHaveValue("3");
  });

  it("reads a money-out column as negative even though the file has no sign", () => {
    renderImport({ parsedRows: SPLIT_CSV });

    const rows = previewRows();
    expect(within(rows[0]).getByText("-1,234.56")).toBeInTheDocument();
    expect(within(rows[0]).getByText("out")).toBeInTheDocument();
    expect(within(rows[1]).getByText("2,000.00")).toBeInTheDocument();
    expect(within(rows[1]).getByText("in")).toBeInTheDocument();
  });

  it("shows a payment out as negative in the preview", () => {
    renderImport();

    const rows = previewRows();
    expect(within(rows[0]).getByText("-1,234.56")).toBeInTheDocument();
    expect(within(rows[0]).getByText("ACME SUPPLY CO")).toBeInTheDocument();
    expect(within(rows[1]).getByText("2,000.00")).toBeInTheDocument();
  });

  it("formats statement dates in UTC so a March row never reads as February", () => {
    renderImport({
      parsedRows: [
        ["Date", "Description", "Amount"],
        ["2026-03-01", "FIRST OF THE MONTH", "-10.00"]
      ]
    });

    expect(within(previewRows()[0]).getByText("Mar 1, 2026")).toBeInTheDocument();
  });

  it("lets a wrong guess be overridden, and the preview follows", () => {
    renderImport({
      parsedRows: [
        // Two date-ish headers: the guess takes the first, which is wrong here.
        ["Posted Date", "Effective Date", "Description", "Amount"],
        ["03/04/2026", "03/06/2026", "ACME SUPPLY CO", "-1234.56"]
      ]
    });

    expect(within(previewRows()[0]).getByText("Mar 4, 2026")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText(/Date column/i), { target: { value: "1" } });

    expect(within(previewRows()[0]).getByText("Mar 6, 2026")).toBeInTheDocument();
    expect(within(previewRows()[0]).queryByText("Mar 4, 2026")).not.toBeInTheDocument();
  });

  it("imports the mapped rows without forcing", () => {
    const { onImport } = renderImport();

    fireEvent.click(screen.getByRole("button", { name: /^Import 3 transactions into Operating checking$/ }));

    expect(onImport).toHaveBeenCalledWith(
      [
        { transaction_date: "2026-03-04", amount: "-1234.56", description: "ACME SUPPLY CO" },
        { transaction_date: "2026-03-05", amount: "2000.00", description: "CUSTOMER PAYMENT" },
        { transaction_date: "2026-03-06", amount: "-12.00", description: "MONTHLY FEE" }
      ],
      false
    );
  });

  it("says plainly how many rows imported", () => {
    renderImport({ importResult: { imported: 42, duplicates: [] } });

    expect(screen.getByText("Imported 42 transactions")).toBeInTheDocument();
  });

  const RESULT_WITH_DUPES: StatementImportResult = {
    imported: 2,
    duplicates: [
      { transaction_date: "2026-03-04", amount: "-1234.56", description: "ACME SUPPLY CO" },
      { transaction_date: "2026-03-06", amount: "-12.00", description: "MONTHLY FEE" }
    ]
  };

  it("presents duplicates as skipped rather than failed", () => {
    renderImport({ importResult: RESULT_WITH_DUPES });

    expect(screen.getByText(/2 rows were skipped — already on file/i)).toBeInTheDocument();
    expect(screen.getByText(/Not an error/i)).toBeInTheDocument();
    // Skipped rows are reported outside the error channel entirely.
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("lists the skipped rows so a person can judge them", () => {
    renderImport({ importResult: RESULT_WITH_DUPES });

    // The duplicate report renders the last table on the screen.
    const tables = screen.getAllByRole("table");
    const rows = within(tables[tables.length - 1]).getAllByRole("row").slice(1);

    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByText("Mar 4, 2026")).toBeInTheDocument();
    expect(within(rows[0]).getByText("-1,234.56")).toBeInTheDocument();
  });

  it("re-sends only the skipped rows when a person imports them anyway", () => {
    const { onImport } = renderImport({ importResult: RESULT_WITH_DUPES });

    fireEvent.click(screen.getByRole("button", { name: "Import the 2 skipped rows anyway" }));

    expect(onImport).toHaveBeenCalledWith(
      [
        { transaction_date: "2026-03-04", amount: "-1234.56", description: "ACME SUPPLY CO" },
        { transaction_date: "2026-03-06", amount: "-12.00", description: "MONTHLY FEE" }
      ],
      true
    );
  });

  it("offers no import-anyway action when nothing was skipped", () => {
    renderImport({ importResult: { imported: 3, duplicates: [] } });

    expect(screen.queryByRole("button", { name: /anyway/i })).not.toBeInTheDocument();
  });

  it("reports rows that cannot be read rather than importing them blank", () => {
    renderImport({
      parsedRows: [
        ["Date", "Description", "Amount"],
        ["2026-03-04", "ACME SUPPLY CO", "-1234.56"],
        ["", "TOTAL", "987.44"]
      ]
    });

    expect(screen.getByText(/1 row has no readable date or amount/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^Import 1 transaction into Operating checking$/ })).toBeEnabled();
  });

  it("holds the import while one is in flight", () => {
    renderImport({ importing: true });

    expect(
      screen.getByRole("button", { name: /^Import 3 transactions into Operating checking$/ })
    ).toBeDisabled();
    expect(screen.getByText("Importing…")).toBeInTheDocument();
  });
});
