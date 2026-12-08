"use client";

import { useCallback, useEffect, useState } from "react";
import { CalendarDays, Plus, RefreshCw, Trash2, UserPlus } from "lucide-react";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import type {
  InvoiceCreateInput,
  InvoiceDetail,
  InvoiceLineInput,
  PartySummary,
  TaxCodeSummary
} from "./types";
import { CustomerDrawer } from "./CustomerDrawer";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";
import { Input, Select } from "@/components/ui/Form";
import { formatMoney, isDecimal, multiplyMoney, sumMoney } from "@/lib/money";

type LineState = {
  description: string;
  quantity: string;
  unit_price: string;
  tax_code_id: string;
};

const CURRENCIES = ["USD", "GBP", "EUR", "CAD", "AUD"];

function blankLine(): LineState {
  return { description: "", quantity: "1", unit_price: "0", tax_code_id: "" };
}

/** Today in the input's own `yyyy-mm-dd` form, in the user's timezone. */
function today(): string {
  const now = new Date();
  const month = `${now.getMonth() + 1}`.padStart(2, "0");
  const day = `${now.getDate()}`.padStart(2, "0");
  return `${now.getFullYear()}-${month}-${day}`;
}

/**
 * Create an invoice by hand, with no order behind it.
 *
 * Money here is never a float. A line's total is `quantity × unit_price` in
 * exact decimal arithmetic (`lib/money.ts`), and the figures posted are the
 * strings the user typed — the server recalculates every one of them and owns
 * the tax, so the footer says "excl. tax" rather than guessing at a rate the
 * API does not publish.
 */
export function InvoiceForm({
  businessId,
  client,
  onSuccess,
  onCancel
}: {
  businessId: string;
  client: AmoebaApiClient;
  onSuccess: (invoice: InvoiceDetail) => void;
  onCancel: () => void;
}) {
  const [customers, setCustomers] = useState<PartySummary[]>([]);
  const [customersLoading, setCustomersLoading] = useState(businessId !== "all");
  const [customersError, setCustomersError] = useState<string | null>(null);
  const [taxCodes, setTaxCodes] = useState<TaxCodeSummary[]>([]);
  const [customerId, setCustomerId] = useState("");
  const [currency, setCurrency] = useState("USD");
  const [issueDate, setIssueDate] = useState(today());
  const [dueDate, setDueDate] = useState("");
  const [notes, setNotes] = useState("");
  const [lines, setLines] = useState<LineState[]>([blankLine()]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [customerDrawerOpen, setCustomerDrawerOpen] = useState(false);

  // `/customers` is the mounted route — `parties.py` is a factory consumed by
  // customers.py/vendors.py and is never mounted at `/parties`. `limit` is
  // capped at 100 server-side (`le=100`); anything higher is a 422.
  const loadCustomers = useCallback(async () => {
    if (businessId === "all") return;
    setCustomersLoading(true);
    setCustomersError(null);
    try {
      const response = await client.get<PartySummary[]>(
        `/v1/businesses/${businessId}/customers?limit=100`
      );
      setCustomers(response.data);
    } catch (caught: unknown) {
      setCustomers([]);
      setCustomersError(
        caught instanceof Error
          ? `Could not load customers: ${caught.message}`
          : "Could not load customers."
      );
    } finally {
      setCustomersLoading(false);
    }
  }, [businessId, client]);

  useEffect(() => {
    void loadCustomers();
  }, [loadCustomers]);

  // Sales-side codes only, and only those with a rate in effect — a code the
  // server would refuse has no business being offered. A failure here leaves
  // the picker empty rather than blocking the form: an untaxed invoice is a
  // valid invoice.
  useEffect(() => {
    if (businessId === "all") return;
    let live = true;
    client
      .get<TaxCodeSummary[]>(`/v1/businesses/${businessId}/tax-codes?direction=output`)
      .then((response) => {
        if (live) setTaxCodes(response.data);
      })
      .catch(() => {
        if (live) setTaxCodes([]);
      });
    return () => {
      live = false;
    };
  }, [businessId, client]);

  function addLine() {
    setLines((previous) => [...previous, blankLine()]);
  }

  function removeLine(index: number) {
    setLines((previous) => previous.filter((_, i) => i !== index));
  }

  function updateLine(index: number, field: keyof LineState, value: string) {
    setLines((previous) =>
      previous.map((line, i) => (i === index ? { ...line, [field]: value } : line))
    );
  }

  const filledLines = lines.filter((line) => line.description.trim() !== "");
  const lineSubtotals = filledLines.map((line) =>
    multiplyMoney(line.quantity, line.unit_price)
  );
  const subtotal = lineSubtotals.every((value): value is string => value !== null)
    ? sumMoney(lineSubtotals)
    : null;

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (!customerId) {
      setError("Select a customer.");
      return;
    }
    if (filledLines.length === 0) {
      setError("Add at least one line item with a description.");
      return;
    }
    const malformed = filledLines.find(
      (line) => !isDecimal(line.quantity) || !isDecimal(line.unit_price)
    );
    if (malformed) {
      setError(
        `Quantity and unit price must be numbers — check “${malformed.description.trim()}”.`
      );
      return;
    }
    if (dueDate && issueDate && dueDate < issueDate) {
      setError("The due date cannot be before the issue date.");
      return;
    }

    setSaving(true);
    setError(null);
    try {
      const payload: InvoiceCreateInput = {
        customer_id: customerId,
        currency,
        issue_date: issueDate || undefined,
        due_date: dueDate || undefined,
        customer_notes: notes.trim() || undefined,
        lines: filledLines.map(
          (line): InvoiceLineInput => ({
            description: line.description.trim(),
            quantity: line.quantity,
            unit_price: line.unit_price,
            tax_code_id: line.tax_code_id || null
          })
        )
      };
      const result = await client.post<InvoiceDetail>(
        `/v1/businesses/${businessId}/invoices`,
        payload
      );
      onSuccess(result.data);
    } catch (caught: unknown) {
      setError(caught instanceof Error ? caught.message : "Failed to create invoice.");
    } finally {
      setSaving(false);
    }
  }

  if (businessId === "all") {
    return (
      <Panel as="div">
        <p className="text-muted">Select a specific business to create an invoice.</p>
      </Panel>
    );
  }

  return (
    <>
      <form onSubmit={handleSubmit} className="grid gap-4 max-w-[820px]">
        {error && (
          <div
            role="alert"
            className="p-3 rounded border border-red/30 bg-red/5 text-red text-sm"
          >
            {error}
          </div>
        )}

        {/* ── Invoice details ──────────────────────────────────────────────── */}
        <Panel as="div" className="grid gap-4">
          <h2 className="m-0">Invoice Details</h2>
          <div className="grid grid-cols-2 gap-4 items-start">
            {/* Customer */}
            <div className="grid gap-1.5">
              <div className="flex items-center justify-between">
                <label
                  className="text-xs text-muted font-bold uppercase"
                  htmlFor="invoice-customer"
                >
                  Customer *
                </label>
                <button
                  type="button"
                  className="flex items-center gap-1 text-xs text-teal hover:text-teal/80 transition-colors"
                  onClick={() => setCustomerDrawerOpen(true)}
                >
                  <UserPlus size={11} /> New customer
                </button>
              </div>
              <Select
                id="invoice-customer"
                value={customerId}
                onChange={(event) => setCustomerId(event.target.value)}
                disabled={customersLoading || customersError !== null}
                required
              >
                <option value="">
                  {customersLoading
                    ? "Loading customers…"
                    : customersError
                      ? "Customers unavailable"
                      : "Select customer…"}
                </option>
                {customers.map((customer) => (
                  <option key={customer.id} value={customer.id}>
                    {customer.display_name}
                  </option>
                ))}
              </Select>
              {customersError && (
                <div role="alert" className="flex items-center gap-2 text-xs text-red">
                  <span>Could not load customers.</span>
                  <Button
                    type="button"
                    variant="ghost"
                    className="text-xs"
                    onClick={() => void loadCustomers()}
                  >
                    <RefreshCw size={11} />
                    Retry
                  </Button>
                </div>
              )}
              {!customersError && !customersLoading && customers.length === 0 && (
                <p className="text-xs text-muted m-0">
                  No customers yet — use “New customer” to add one.
                </p>
              )}
            </div>

            {/* Currency */}
            <div className="grid gap-1.5">
              <label
                className="text-xs text-muted font-bold uppercase"
                htmlFor="invoice-currency"
              >
                Currency
              </label>
              <Select
                id="invoice-currency"
                value={currency}
                onChange={(event) => setCurrency(event.target.value)}
              >
                {CURRENCIES.map((code) => (
                  <option key={code} value={code}>
                    {code}
                  </option>
                ))}
              </Select>
            </div>

            {/* Issue date */}
            <div className="grid gap-1.5">
              <label
                className="text-xs text-muted font-bold uppercase"
                htmlFor="invoice-issue-date"
              >
                Issue Date
              </label>
              <div className="relative flex items-center">
                <span className="absolute left-3 text-muted pointer-events-none">
                  <CalendarDays size={14} />
                </span>
                <Input
                  id="invoice-issue-date"
                  type="date"
                  className="pl-9 w-full"
                  value={issueDate}
                  onChange={(event) => setIssueDate(event.target.value)}
                />
              </div>
            </div>

            {/* Due date */}
            <div className="grid gap-1.5">
              <label
                className="text-xs text-muted font-bold uppercase"
                htmlFor="invoice-due-date"
              >
                Due Date
              </label>
              <div className="relative flex items-center">
                <span className="absolute left-3 text-muted pointer-events-none">
                  <CalendarDays size={14} />
                </span>
                <Input
                  id="invoice-due-date"
                  type="date"
                  className="pl-9 w-full"
                  value={dueDate}
                  min={issueDate || undefined}
                  onChange={(event) => setDueDate(event.target.value)}
                />
              </div>
            </div>

            {/* Customer notes */}
            <div className="grid gap-1.5 col-span-2">
              <label
                className="text-xs text-muted font-bold uppercase"
                htmlFor="invoice-notes"
              >
                Notes for the customer
              </label>
              <Input
                id="invoice-notes"
                type="text"
                value={notes}
                onChange={(event) => setNotes(event.target.value)}
                placeholder="Shown on the invoice…"
              />
            </div>
          </div>
        </Panel>

        {/* ── Line items ───────────────────────────────────────────────────── */}
        <Panel as="div" className="grid gap-3">
          <h2 className="m-0">Line Items</h2>

          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-sm">
              <thead>
                <tr>
                  <th className="p-[8px_10px] border-b border-line text-left text-muted text-xs font-bold uppercase">
                    Description
                  </th>
                  <th className="p-[8px_10px] border-b border-line text-right text-muted text-xs font-bold uppercase w-20">
                    Qty
                  </th>
                  <th className="p-[8px_10px] border-b border-line text-right text-muted text-xs font-bold uppercase w-28">
                    Unit Price
                  </th>
                  <th className="p-[8px_10px] border-b border-line text-left text-muted text-xs font-bold uppercase w-40">
                    Tax Code
                  </th>
                  <th className="p-[8px_10px] border-b border-line text-right text-muted text-xs font-bold uppercase w-28">
                    Line Total
                  </th>
                  <th className="p-[8px_10px] border-b border-line w-10" />
                </tr>
              </thead>
              <tbody>
                {lines.map((line, index) => {
                  const lineSubtotal = multiplyMoney(line.quantity, line.unit_price);
                  const position = index + 1;
                  return (
                    <tr key={index}>
                      <td className="p-[6px_10px]">
                        <Input
                          className="w-full"
                          type="text"
                          aria-label={`Line ${position} description`}
                          value={line.description}
                          onChange={(event) =>
                            updateLine(index, "description", event.target.value)
                          }
                          placeholder="Description of goods or services"
                        />
                      </td>
                      <td className="p-[6px_10px]">
                        <Input
                          className="w-full text-right"
                          type="number"
                          min="0.000001"
                          step="any"
                          aria-label={`Line ${position} quantity`}
                          value={line.quantity}
                          onChange={(event) =>
                            updateLine(index, "quantity", event.target.value)
                          }
                        />
                      </td>
                      <td className="p-[6px_10px]">
                        <Input
                          className="w-full text-right"
                          type="number"
                          min="0"
                          step="any"
                          aria-label={`Line ${position} unit price`}
                          value={line.unit_price}
                          onChange={(event) =>
                            updateLine(index, "unit_price", event.target.value)
                          }
                        />
                      </td>
                      <td className="p-[6px_10px]">
                        <Select
                          className="w-full text-xs"
                          aria-label={`Line ${position} tax code`}
                          value={line.tax_code_id}
                          onChange={(event) =>
                            updateLine(index, "tax_code_id", event.target.value)
                          }
                        >
                          <option value="">— No tax —</option>
                          {taxCodes.map((code) => (
                            <option key={code.id} value={code.id}>
                              {code.tax_code} · {code.name}
                            </option>
                          ))}
                        </Select>
                      </td>
                      <td className="p-[6px_10px] text-right font-mono">
                        {lineSubtotal === null ? "—" : formatMoney(lineSubtotal, currency)}
                      </td>
                      <td className="p-[6px_10px] text-center">
                        {lines.length > 1 && (
                          <button
                            type="button"
                            className="text-muted hover:text-red"
                            onClick={() => removeLine(index)}
                            aria-label={`Remove line ${position}`}
                          >
                            <Trash2 size={13} />
                          </button>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          <div className="flex items-center gap-3">
            <Button type="button" variant="ghost" className="text-xs" onClick={addLine}>
              <Plus size={13} /> Add line
            </Button>
          </div>

          {/* Totals footer. Tax is the server's: it resolves each line's code to
              the rate in effect on the issue date, which the API does not
              publish, so claiming a tax figure here would be a guess. */}
          <div className="border-t border-line pt-3 grid gap-1 text-sm">
            <div className="flex justify-between">
              <span className="text-muted">Subtotal</span>
              <span className="font-mono" data-testid="invoice-subtotal">
                {subtotal === null ? "—" : formatMoney(subtotal, currency)}
              </span>
            </div>
            <div className="flex justify-between font-medium">
              <span>Total (excl. tax)</span>
              <span className="font-mono" data-testid="invoice-total">
                {subtotal === null ? "—" : formatMoney(subtotal, currency)}
              </span>
            </div>
            <p className="text-xs text-muted m-0">
              Tax is calculated by the server from each line’s tax code when the
              invoice is created.
            </p>
          </div>
        </Panel>

        {/* ── Form actions ─────────────────────────────────────────────────── */}
        <div className="flex gap-3 justify-end">
          <Button type="button" variant="ghost" onClick={onCancel} disabled={saving}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" disabled={saving}>
            {saving ? "Creating…" : "Create Invoice"}
          </Button>
        </div>
      </form>

      {/* Drawer is a sibling of the form, not nested inside it. */}
      <CustomerDrawer
        open={customerDrawerOpen}
        onClose={() => setCustomerDrawerOpen(false)}
        businessId={businessId}
        businessLabel=""
        client={client}
        onSuccess={(party) => {
          setCustomers((previous) => [...previous, party]);
          setCustomerId(party.id);
          setCustomerDrawerOpen(false);
        }}
      />
    </>
  );
}
