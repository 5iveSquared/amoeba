"use client";

import { type ChangeEvent, useId, useState } from "react";
import { ArrowRightLeft, CheckCircle2, Copy, FileSpreadsheet, Info, Upload } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Field, Select } from "@/components/ui/Form";
import { Panel } from "@/components/ui/Panel";
import { Table, Td, Th } from "@/components/ui/Table";

/** A row the server refused because an identical one is already on file. */
export type StatementDuplicate = {
  /** Bare `YYYY-MM-DD`. */
  transaction_date: string;
  /** Decimal string, signed. Negative is money out. */
  amount: string;
  description?: string | null;
};

/**
 * A row that lands on the same day for the same amount as one already on file,
 * worded differently — the shape one transaction takes when it arrives from a
 * second source, which the exact fingerprint cannot see.
 */
export type PossibleStatementDuplicate = StatementDuplicate & {
  existing_descriptions: string[];
};

export type StatementImportResult = {
  imported: number;
  duplicates: StatementDuplicate[];
  possible_duplicates?: PossibleStatementDuplicate[];
};

/**
 * One statement line, after the CSV columns have been mapped.
 *
 * This is the shape the import endpoint takes; the column mapping is a
 * property of the file, not of the account, so it is resolved here and never
 * leaves the component.
 */
export type StatementImportRow = {
  /** Bare `YYYY-MM-DD`. */
  transaction_date: string;
  /** Decimal string, signed. Negative is money out. */
  amount: string;
  description?: string;
};

export type StatementImportProps = {
  /** The bank account being imported into. Named on every action. */
  accountName: string;
  /** Raw CSV rows, header included, exactly as parsed. Empty until a file lands. */
  parsedRows: string[][];
  onFileSelected: (file: File) => void;
  /**
   * `force` re-sends rows the server previously flagged as duplicates. Only
   * the flagged rows are re-sent — see `ImportResult` below.
   */
  onImport: (rows: StatementImportRow[], force: boolean) => void;
  importResult?: StatementImportResult;
  importing?: boolean;
};

/** How the amount is spread across columns. Banks do it both ways. */
type AmountMode = "signed" | "split";

type Mapping = {
  hasHeader: boolean;
  amountMode: AmountMode;
  /** Column indexes, or -1 for "not chosen". */
  dateColumn: number;
  descriptionColumn: number;
  amountColumn: number;
  moneyOutColumn: number;
  moneyInColumn: number;
};

const PREVIEW_LIMIT = 5;

const DAY = new Intl.DateTimeFormat("en-US", {
  year: "numeric",
  month: "short",
  day: "numeric",
  timeZone: "UTC"
});

/**
 * `YYYY-MM-DD` read as UTC midnight and formatted in UTC.
 *
 * Formatting in the viewer's zone would slide every March 1st back into
 * February for anyone west of Greenwich, which lands transactions in the wrong
 * month on a screen whose whole job is which month things happened in.
 */
export function day(value: string): string {
  const parsed = new Date(`${value}T00:00:00Z`);
  return Number.isNaN(parsed.getTime()) ? value : DAY.format(parsed);
}

/**
 * Format a decimal string for display without touching `Number`.
 *
 * These figures tie out against a trial balance; a round-trip through a float
 * is how a cent goes missing at scale. Grouping and padding are string work.
 */
export function money(value: string): string {
  const negative = value.trim().startsWith("-");
  const [whole, fraction = ""] = value.replace("-", "").split(".");
  const grouped = (whole || "0").replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const rendered = `${grouped}.${fraction.padEnd(2, "0").slice(0, 2)}`;
  // A leading minus, not parentheses. On a statement the sign is the fact
  // being checked, and a bracket is easy to skim past.
  return negative ? `-${rendered}` : rendered;
}

/** Thousands separators for a plain integer count. */
function count(value: number): string {
  return String(value).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

/**
 * Turn whatever the bank wrote into a signed decimal string.
 *
 * Handles `$1,234.56`, `(1,234.56)`, `1234.56-` and `-1,234.56`. Returns null
 * when there is no number in the cell at all, which is how blank debit/credit
 * halves and footer rows get skipped.
 */
export function normalizeAmount(raw: string): string | null {
  const text = (raw ?? "").trim();
  if (!text) return null;
  const parenthesised = /^\(.*\)$/.test(text);
  const trailingMinus = /-\s*$/.test(text);
  const leadingMinus = /^-/.test(text);
  const digits = text.replace(/[^0-9.]/g, "");
  if (!digits || !/[0-9]/.test(digits)) return null;
  // Keep only the first decimal point; `1.234.56` is a thousands separator
  // style, not two numbers.
  const [whole, ...rest] = digits.split(".");
  const body = rest.length > 0 ? `${whole}.${rest.join("")}` : whole;
  const negative = parenthesised || trailingMinus || leadingMinus;
  if (!negative) return body;
  // `-0.00` is zero; a signed zero would read as an outgoing payment.
  return /^0*\.?0*$/.test(body) ? body : `-${body}`;
}

/** Negate a positive magnitude — the money-out column carries no sign. */
function negated(value: string): string {
  if (value.startsWith("-")) return value;
  return /^0*\.?0*$/.test(value) ? value : `-${value}`;
}

/**
 * `03/14/2026`, `14/03/2026`, `2026-03-14`, `Mar 14, 2026` → `2026-03-14`.
 *
 * Ambiguous slash dates are read month-first, which is what US bank exports
 * write; a day-first file shows visibly wrong dates in the preview, which is
 * exactly why the preview exists. Returns null when nothing parses, and those
 * rows are reported as unreadable rather than guessed at.
 */
export function normalizeDate(raw: string): string | null {
  const text = (raw ?? "").trim();
  if (!text) return null;

  const iso = /^(\d{4})-(\d{1,2})-(\d{1,2})/.exec(text);
  if (iso) return `${iso[1]}-${iso[2].padStart(2, "0")}-${iso[3].padStart(2, "0")}`;

  const slashed = /^(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})$/.exec(text);
  if (slashed) {
    const year = slashed[3].length === 2 ? `20${slashed[3]}` : slashed[3];
    return `${year}-${slashed[1].padStart(2, "0")}-${slashed[2].padStart(2, "0")}`;
  }

  const parsed = new Date(`${text} UTC`);
  if (Number.isNaN(parsed.getTime())) return null;
  return parsed.toISOString().slice(0, 10);
}

const DATE_HINTS = [/^(transaction |posting |posted |value |booking )?date$/i, /date/i, /^posted$/i];
const DESCRIPTION_HINTS = [
  /^(description|memo|payee|details|narrative|particulars|reference)$/i,
  /description|memo|payee|details|narrative/i
];
const AMOUNT_HINTS = [/^amount$/i, /^(transaction )?amount$/i, /amount|value/i];
const MONEY_OUT_HINTS = [/^(debit|withdrawal|withdrawals|money out|paid out|charges?)$/i, /debit|withdraw|out/i];
const MONEY_IN_HINTS = [/^(credit|deposit|deposits|money in|paid in)$/i, /credit|deposit|in$/i];

/**
 * Rank each header against the hints in order, so an exact "Date" beats a
 * "Date Posted Description" that merely contains the word.
 */
function guessColumn(header: string[], hints: RegExp[]): number {
  for (const hint of hints) {
    const index = header.findIndex((cell) => hint.test((cell ?? "").trim()));
    if (index >= 0) return index;
  }
  return -1;
}

/**
 * A first guess at the mapping — offered, never applied silently.
 *
 * Every bank exports different headers, and a wrong guess that nobody is asked
 * about imports garbage that then has to be unpicked from the ledger. So the
 * guess is pre-selected in controls the user can see and change, and the
 * preview below them shows what the guess actually produced.
 */
export function guessMapping(rows: string[][]): Mapping {
  const header = rows[0] ?? [];
  const looksLikeHeader = header.some((cell) => /[a-z]/i.test(cell ?? "")) && !normalizeDate(header[0] ?? "");
  const amountColumn = guessColumn(header, AMOUNT_HINTS);
  const moneyOutColumn = guessColumn(header, MONEY_OUT_HINTS);
  const moneyInColumn = guessColumn(header, MONEY_IN_HINTS);
  // "Debit Amount" / "Credit Amount" both match the loose amount hint, so a
  // header that is literally `Amount` is what settles it for the signed mode.
  const namedAmount = guessColumn(header, [/^amount$/i, /^(transaction )?amount$/i]);
  const split =
    namedAmount < 0 && moneyOutColumn >= 0 && moneyInColumn >= 0 && moneyOutColumn !== moneyInColumn;

  return {
    hasHeader: looksLikeHeader,
    amountMode: split ? "split" : "signed",
    dateColumn: guessColumn(header, DATE_HINTS),
    descriptionColumn: guessColumn(header, DESCRIPTION_HINTS),
    amountColumn,
    moneyOutColumn,
    moneyInColumn
  };
}

type MappedRow = {
  index: number;
  raw: string[];
  row: StatementImportRow | null;
  /** Why the row could not be mapped, when it could not. */
  problem?: string;
};

function mapRows(rows: string[][], mapping: Mapping): MappedRow[] {
  const body = mapping.hasHeader ? rows.slice(1) : rows;
  return body.map((raw, index) => {
    const transactionDate = normalizeDate(raw[mapping.dateColumn] ?? "");
    if (!transactionDate) {
      return { index, raw, row: null, problem: "no readable date" };
    }

    let amount: string | null = null;
    if (mapping.amountMode === "signed") {
      amount = normalizeAmount(raw[mapping.amountColumn] ?? "");
    } else {
      const out = normalizeAmount(raw[mapping.moneyOutColumn] ?? "");
      const inbound = normalizeAmount(raw[mapping.moneyInColumn] ?? "");
      // Money out is the negative side. Reading a debit column as positive is
      // the single most expensive mistake this screen can make.
      if (out !== null) amount = negated(out);
      else if (inbound !== null) amount = inbound;
    }
    if (amount === null) {
      return { index, raw, row: null, problem: "no readable amount" };
    }

    const description = (raw[mapping.descriptionColumn] ?? "").trim();
    const row: StatementImportRow = { transaction_date: transactionDate, amount };
    if (description) row.description = description;
    return { index, raw, row };
  });
}

function columnLabel(header: string[], index: number): string {
  const name = (header[index] ?? "").trim();
  return name ? `${name} (column ${index + 1})` : `Column ${index + 1}`;
}

function ColumnSelect({
  id,
  label,
  hint,
  header,
  columnCount,
  value,
  optional,
  onChange
}: {
  id: string;
  label: string;
  hint?: string;
  header: string[];
  columnCount: number;
  value: number;
  optional?: boolean;
  onChange: (index: number) => void;
}) {
  return (
    <Field htmlFor={id} label={label} required={!optional}>
      <Select id={id} value={String(value)} onChange={(event) => onChange(Number(event.target.value))}>
        <option value="-1">{optional ? "None" : "Choose a column…"}</option>
        {Array.from({ length: columnCount }, (_, index) => (
          <option key={index} value={String(index)}>
            {columnLabel(header, index)}
          </option>
        ))}
      </Select>
      {hint ? <p className="m-0 text-faint text-[11px] leading-normal">{hint}</p> : null}
    </Field>
  );
}

export function AmountCell({ amount }: { amount: string }) {
  const negative = amount.startsWith("-");
  return (
    <span className="inline-flex items-baseline gap-1.5 justify-end">
      <span className={`tabular-nums text-[13px] ${negative ? "text-red" : "text-green"}`}>{money(amount)}</span>
      <span className="text-faint text-[11px]">{negative ? "out" : "in"}</span>
    </span>
  );
}

/**
 * Rows that match something already on file by day and amount, but not wording.
 *
 * This is the same transaction arriving from a second source — a PDF of a month
 * already imported as CSV, most often. The exact fingerprint cannot see it,
 * because two sources never word a description identically, so without this the
 * account quietly doubles and every later reconciliation is wrong by the total.
 *
 * It is a warning and not a refusal: two $12.00 fees on one day are also real.
 * Both descriptions are shown side by side so the person can decide by reading
 * them rather than by trusting the warning.
 */
function PossibleDuplicateReport({
  possibleDuplicates,
  accountName,
  importing,
  onImportAnyway
}: {
  possibleDuplicates: PossibleStatementDuplicate[];
  accountName: string;
  importing: boolean;
  onImportAnyway: () => void;
}) {
  return (
    <div className="grid gap-2.5 rounded border border-amber/30 bg-amber/5 p-3">
      <div className="flex gap-2.5">
        <Info size={16} aria-hidden="true" className="shrink-0 mt-px text-amber" />
        <div>
          <strong className="text-sm">
            {count(possibleDuplicates.length)}{" "}
            {possibleDuplicates.length === 1 ? "row looks" : "rows look"} like{" "}
            {possibleDuplicates.length === 1 ? "a transaction" : "transactions"} already on file
          </strong>
          <p className="m-0 mt-1 text-muted text-xs leading-normal">
            Same day and same amount as something in {accountName}, worded differently — which is
            what one transaction looks like when it arrives from a second source, such as a PDF of a
            month already imported from CSV. Importing it would count the money twice. If these are
            genuinely separate transactions, import them anyway.
          </p>
        </div>
      </div>

      <div className="overflow-x-auto">
        <Table>
          <thead>
            <tr>
              <Th scope="col">Date</Th>
              <Th scope="col">In this file</Th>
              <Th scope="col">Already on file</Th>
              <Th scope="col" className="text-right">
                Amount
              </Th>
            </tr>
          </thead>
          <tbody>
            {possibleDuplicates.map((duplicate, index) => (
              <tr key={index}>
                <Td className="whitespace-nowrap">{day(duplicate.transaction_date)}</Td>
                <Td className="text-muted">{duplicate.description ?? "—"}</Td>
                <Td className="text-muted">{duplicate.existing_descriptions.join(" · ")}</Td>
                <Td className="text-right">
                  <AmountCell amount={duplicate.amount} />
                </Td>
              </tr>
            ))}
          </tbody>
        </Table>
      </div>

      <Button type="button" variant="ghost" onClick={onImportAnyway} disabled={importing}>
        {importing ? "Importing…" : "These are separate — import them"}
      </Button>
    </div>
  );
}

/**
 * Rows the server already had, shown as skipped rather than failed.
 *
 * Re-importing an overlapping statement range is the normal way people work —
 * they export the last 90 days every time. Colouring that red trains people to
 * ignore the one screen that tells them what went into their books. But two
 * identical payments on one day are also perfectly real, and only a person can
 * tell which case this is, so the override is offered right here.
 */
function DuplicateReport({
  duplicates,
  accountName,
  importing,
  onImportAnyway
}: {
  duplicates: StatementDuplicate[];
  accountName: string;
  importing: boolean;
  onImportAnyway: () => void;
}) {
  return (
    <div className="grid gap-2.5 p-3 rounded border border-teal/[0.16] bg-teal/[0.06]">
      <div className="flex gap-2.5">
        <Copy size={15} aria-hidden="true" className="shrink-0 mt-px text-teal" />
        <div>
          <strong className="text-sm">
            {duplicates.length} {duplicates.length === 1 ? "row was" : "rows were"} skipped — already on file
          </strong>
          <p className="m-0 mt-1 text-muted text-xs leading-normal">
            Not an error. These match transactions already imported into {accountName}, which is what happens when
            statement ranges overlap. If any of them is genuinely a second payment of the same amount on the same
            day, import it anyway — nothing else can tell the difference.
          </p>
        </div>
      </div>

      <div className="overflow-x-auto">
        <Table>
          <thead>
            <tr>
              <Th scope="col">Date</Th>
              <Th scope="col">Description</Th>
              <Th scope="col" className="text-right">
                Amount
              </Th>
            </tr>
          </thead>
          <tbody>
            {duplicates.map((duplicate, index) => (
              <tr key={`${duplicate.transaction_date}-${duplicate.amount}-${index}`}>
                <Td className="whitespace-nowrap">{day(duplicate.transaction_date)}</Td>
                <Td className="text-muted">{duplicate.description || "—"}</Td>
                <Td className="text-right">
                  <AmountCell amount={duplicate.amount} />
                </Td>
              </tr>
            ))}
          </tbody>
        </Table>
      </div>

      <div>
        <Button
          variant="ghost"
          type="button"
          aria-label={`Import the ${duplicates.length} skipped ${
            duplicates.length === 1 ? "row" : "rows"
          } anyway`}
          aria-busy={importing}
          disabled={importing}
          onClick={onImportAnyway}
        >
          <Upload size={14} aria-hidden="true" /> Import them anyway
        </Button>
      </div>
    </div>
  );
}

/**
 * CSV statement import, with the column mapping made visible.
 *
 * Presentational: the file is handed straight back through `onFileSelected`,
 * the parsed rows come back in through `parsedRows`, and importing reports
 * mapped rows. Nothing here fetches or parses a file.
 *
 * The shape of the screen follows the two ways a statement import goes wrong
 * silently. Columns get read as the wrong field, so the mapping is chosen in
 * the open and previewed before anything commits. And signs get lost — a
 * debit column read as a positive number inverts the books — so every preview
 * row states its direction in words as well as its sign.
 */
export function StatementImport({
  accountName,
  parsedRows,
  onFileSelected,
  onImport,
  importResult,
  importing = false
}: StatementImportProps) {
  const uid = useId();
  const fileId = `${uid}-file`;

  const [mapping, setMapping] = useState<Mapping>(() => guessMapping(parsedRows));
  // A new file is a new mapping. Re-guessing during render (rather than in an
  // effect) means the controls are never briefly pointed at the old file's
  // columns while a preview is drawn from the new one.
  const [mappedSource, setMappedSource] = useState(parsedRows);
  if (mappedSource !== parsedRows) {
    setMappedSource(parsedRows);
    setMapping(guessMapping(parsedRows));
  }

  // Column labels come from the header row only when there is one; labelling a
  // select with the first transaction's value reads as a column name.
  const header = mapping.hasHeader ? (parsedRows[0] ?? []) : [];
  const columnCount = parsedRows.reduce((widest, row) => Math.max(widest, row.length), 0);
  const mapped = mapRows(parsedRows, mapping);
  const importable = mapped.filter((entry): entry is MappedRow & { row: StatementImportRow } => entry.row !== null);
  const unreadable = mapped.length - importable.length;

  const amountChosen =
    mapping.amountMode === "signed"
      ? mapping.amountColumn >= 0
      : mapping.moneyOutColumn >= 0 || mapping.moneyInColumn >= 0;
  const ready = mapping.dateColumn >= 0 && amountChosen && importable.length > 0;

  function handleFile(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    if (file) onFileSelected(file);
  }

  function update(patch: Partial<Mapping>) {
    setMapping((current) => ({ ...current, ...patch }));
  }

  return (
    <section aria-labelledby="statement-import-heading" className="grid gap-3.5">
      <header>
        <div className="text-teal text-xs font-bold uppercase tracking-[0.07em]">Accounting · {accountName}</div>
        <h2 id="statement-import-heading" className="mb-1">
          Import a Statement
        </h2>
        <p className="m-0 text-muted text-sm leading-normal">
          Every bank names its columns differently, so nothing is assumed. Point each column at what it is, check
          the preview, then import. A PDF skips the mapping — it is read for you and comes back to check.
        </p>
      </header>

      <Panel className="grid gap-2.5">
        <Field htmlFor={fileId} label="Statement file" required>
          <input
            id={fileId}
            type="file"
            accept=".csv,text/csv,.pdf,application/pdf"
            onChange={handleFile}
            className="w-full min-h-[38px] px-3 py-1.5 rounded border border-line bg-[rgba(5,9,11,0.8)] text-text text-sm file:mr-3 file:min-h-7 file:px-2.5 file:rounded file:border-0 file:bg-teal file:text-[#031312] file:text-xs"
          />
        </Field>
        <p className="m-0 text-faint text-[11px] leading-normal">
          CSV or PDF, exported straight from the bank. A CSV is mapped here; a PDF is read for you
          and comes back to check. Nothing is written until you press import.
        </p>
      </Panel>

      {parsedRows.length === 0 ? (
        <Panel>
          <div className="grid place-items-center gap-2 p-6 rounded border border-dashed border-teal/[0.16] text-center">
            <FileSpreadsheet size={22} aria-hidden="true" className="text-muted" />
            <strong className="text-sm">No file chosen yet</strong>
            <p className="m-0 text-muted text-xs leading-normal max-w-md">
              Pick a CSV above. The columns come next — you will see exactly what is about to be imported before
              anything is.
            </p>
          </div>
        </Panel>
      ) : (
        <>
          <Panel className="grid gap-3.5">
            <div>
              <h3 className="m-0 text-sm">Which column is which</h3>
              <p className="m-0 mt-1 text-muted text-xs leading-normal">
                Guessed from the header row. Change anything that is wrong — a mismapped column imports cleanly and
                is wrong forever.
              </p>
            </div>

            <label className="flex items-center gap-2 text-text text-[13px]">
              <input
                type="checkbox"
                className="accent-teal"
                checked={mapping.hasHeader}
                onChange={(event) => update({ hasHeader: event.target.checked })}
              />
              First row is a header, not a transaction
            </label>

            <div className="grid grid-cols-2 gap-y-3.5 gap-x-[18px] max-[640px]:grid-cols-1">
              <ColumnSelect
                id={`${uid}-date`}
                label="Date column"
                header={header}
                columnCount={columnCount}
                value={mapping.dateColumn}
                onChange={(index) => update({ dateColumn: index })}
              />
              <ColumnSelect
                id={`${uid}-description`}
                label="Description column"
                optional
                header={header}
                columnCount={columnCount}
                value={mapping.descriptionColumn}
                onChange={(index) => update({ descriptionColumn: index })}
              />
            </div>

            <fieldset className="grid gap-3 m-0 p-3 border border-line rounded">
              <legend className="px-1.5 text-muted text-xs font-semibold">
                <ArrowRightLeft size={12} aria-hidden="true" className="inline mr-1 align-[-1px]" />
                How the amount is written
              </legend>

              <div className="flex flex-wrap gap-4">
                <label className="flex items-center gap-2 text-text text-[13px]">
                  <input
                    type="radio"
                    className="accent-teal"
                    name={`${uid}-amount-mode`}
                    checked={mapping.amountMode === "signed"}
                    onChange={() => update({ amountMode: "signed" })}
                  />
                  One signed column
                </label>
                <label className="flex items-center gap-2 text-text text-[13px]">
                  <input
                    type="radio"
                    className="accent-teal"
                    name={`${uid}-amount-mode`}
                    checked={mapping.amountMode === "split"}
                    onChange={() => update({ amountMode: "split" })}
                  />
                  Separate money-out and money-in columns
                </label>
              </div>

              {mapping.amountMode === "signed" ? (
                <ColumnSelect
                  id={`${uid}-amount`}
                  label="Amount column"
                  hint="Payments out must already be negative in the file. If they are not, this bank uses two columns — switch above."
                  header={header}
                  columnCount={columnCount}
                  value={mapping.amountColumn}
                  onChange={(index) => update({ amountColumn: index })}
                />
              ) : (
                <div className="grid grid-cols-2 gap-y-3.5 gap-x-[18px] max-[640px]:grid-cols-1">
                  <ColumnSelect
                    id={`${uid}-money-out`}
                    label="Money out (debit) column"
                    hint="Read as negative, whatever sign the file uses."
                    header={header}
                    columnCount={columnCount}
                    value={mapping.moneyOutColumn}
                    onChange={(index) => update({ moneyOutColumn: index })}
                  />
                  <ColumnSelect
                    id={`${uid}-money-in`}
                    label="Money in (credit) column"
                    hint="Read as positive."
                    header={header}
                    columnCount={columnCount}
                    value={mapping.moneyInColumn}
                    onChange={(index) => update({ moneyInColumn: index })}
                  />
                </div>
              )}
            </fieldset>
          </Panel>

          <Panel className="grid gap-3">
            <div>
              <h3 className="m-0 text-sm">
                Preview — first {Math.min(PREVIEW_LIMIT, importable.length)} of {importable.length}{" "}
                {importable.length === 1 ? "row" : "rows"}
              </h3>
              <p className="m-0 mt-1 text-muted text-xs leading-normal">
                This is what will be written. Check the direction column: <strong className="text-text">out</strong>{" "}
                is money leaving the account.
              </p>
            </div>

            <div className="overflow-x-auto">
              <Table>
                <thead>
                  <tr>
                    <Th scope="col">Date</Th>
                    <Th scope="col">Description</Th>
                    <Th scope="col" className="text-right">
                      Amount
                    </Th>
                  </tr>
                </thead>
                <tbody>
                  {importable.slice(0, PREVIEW_LIMIT).map((entry) => (
                    <tr key={entry.index}>
                      <Td className="whitespace-nowrap">{day(entry.row.transaction_date)}</Td>
                      <Td className="text-muted">{entry.row.description ?? "—"}</Td>
                      <Td className="text-right">
                        <AmountCell amount={entry.row.amount} />
                      </Td>
                    </tr>
                  ))}
                  {importable.length === 0 ? (
                    <tr>
                      <Td colSpan={3} className="text-center text-muted">
                        No row can be read with this mapping. Check the date and amount columns above.
                      </Td>
                    </tr>
                  ) : null}
                </tbody>
              </Table>
            </div>

            {unreadable > 0 ? (
              <div className="flex gap-2.5 p-3 rounded border border-amber/30 bg-amber/10">
                <Info size={15} aria-hidden="true" className="shrink-0 mt-px text-amber" />
                <p className="m-0 text-muted text-xs leading-normal">
                  {unreadable} {unreadable === 1 ? "row has" : "rows have"} no readable date or amount with this
                  mapping and will be left out. Totals and footer lines usually look like this; if the number is
                  larger than that, the mapping is wrong.
                </p>
              </div>
            ) : null}

            <div className="flex items-center gap-2.5 flex-wrap">
              <Button
                variant="primary"
                type="button"
                aria-label={`Import ${importable.length} ${
                  importable.length === 1 ? "transaction" : "transactions"
                } into ${accountName}`}
                aria-busy={importing}
                disabled={!ready || importing}
                onClick={() => onImport(importable.map((entry) => entry.row), false)}
              >
                <Upload size={14} aria-hidden="true" />
                {importing ? "Importing…" : `Import ${importable.length} into ${accountName}`}
              </Button>
              {!ready && importable.length === 0 ? (
                <span className="text-faint text-xs">Pick a date column and an amount column first.</span>
              ) : null}
            </div>
          </Panel>
        </>
      )}

      {importResult ? (
        <Panel className="grid gap-3">
          <div className="flex gap-2.5" aria-live="polite">
            <CheckCircle2 size={16} aria-hidden="true" className="shrink-0 mt-px text-green" />
            <div>
              <strong className="text-sm">
                {importResult.imported === 0
                  ? "Nothing new to import"
                  : `Imported ${count(importResult.imported)} ${
                      importResult.imported === 1 ? "transaction" : "transactions"
                    }`}
              </strong>
              <p className="m-0 mt-1 text-muted text-xs leading-normal">
                {importResult.imported === 0
                  ? `Every row in this file was already on ${accountName}.`
                  : `Written to ${accountName} and ready to reconcile.`}
              </p>
            </div>
          </div>

          {(importResult.possible_duplicates ?? []).length > 0 ? (
            <PossibleDuplicateReport
              possibleDuplicates={importResult.possible_duplicates ?? []}
              accountName={accountName}
              importing={importing}
              onImportAnyway={() =>
                onImport(
                  (importResult.possible_duplicates ?? []).map((duplicate) => {
                    const row: StatementImportRow = {
                      transaction_date: duplicate.transaction_date,
                      amount: duplicate.amount
                    };
                    if (duplicate.description) row.description = duplicate.description;
                    return row;
                  }),
                  true
                )
              }
            />
          ) : null}

          {importResult.duplicates.length > 0 ? (
            <DuplicateReport
              duplicates={importResult.duplicates}
              accountName={accountName}
              importing={importing}
              onImportAnyway={() =>
                // Only the skipped rows go back, and only because a person
                // said so. Re-sending the whole file with force would double
                // everything that imported cleanly the first time.
                onImport(
                  importResult.duplicates.map((duplicate) => {
                    const row: StatementImportRow = {
                      transaction_date: duplicate.transaction_date,
                      amount: duplicate.amount
                    };
                    if (duplicate.description) row.description = duplicate.description;
                    return row;
                  }),
                  true
                )
              }
            />
          ) : null}
        </Panel>
      ) : null}
    </section>
  );
}

export default StatementImport;
