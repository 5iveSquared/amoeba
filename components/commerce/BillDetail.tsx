"use client";

import { useEffect, useState } from "react";
import { ArrowLeft, CheckCircle, CreditCard, Edit2, Plus, RefreshCw, RotateCcw, Trash2, X, XCircle } from "lucide-react";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import { PartyForm } from "./PartyForm";
import type { LedgerAccount, PartySummary, PartyDetail, VendorBillDetail as TVendorBillDetail } from "./types";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";
import { Table, Td, Th } from "@/components/ui/Table";
import { Input, Select } from "@/components/ui/Form";

function fmt(value: string, currency: string) {
  return new Intl.NumberFormat("en-US", { style: "currency", currency }).format(Number(value));
}

function fmtQty(value: string) {
  const n = parseFloat(value);
  return isNaN(n) ? value : n.toLocaleString("en-US", { maximumFractionDigits: 4 });
}

function fmtDate(value?: string | null) {
  if (!value) return "—";
  return new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric" }).format(new Date(value));
}

const STATUS_CLASS: Record<string, string> = {
  draft: "text-amber",
  posted: "text-violet",
  partial: "text-blue-400",
  paid: "text-green",
  void: "text-muted",
};

function StatusBadge({ status }: { status: string }) {
  const cls = STATUS_CLASS[status.toLowerCase()] ?? "text-muted";
  return (
    <span className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-xs bg-white/[0.06] ${cls}`}>
      <span className="w-[7px] h-[7px] rounded-full bg-current shadow-[0_0_8px_currentColor]" />
      {status}
    </span>
  );
}

type EditLine = {
  description: string;
  quantity: string;
  unit_price: string;
  expense_account_id: string;
};

type ModalType = "post" | "payment" | "void" | "edit" | "reset_to_draft" | null;

export function BillDetail({
  businessId,
  billId,
  businessLabel,
  client,
  navigate,
}: {
  businessId: string;
  billId: string;
  businessLabel: string;
  client: AmoebaApiClient;
  navigate: (path: string, businessId: string) => void;
}) {
  const [bill, setBill] = useState<TVendorBillDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [modal, setModal] = useState<ModalType>(null);
  const [actionBusy, setActionBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  // Reference data
  const [vendors, setVendors] = useState<PartySummary[]>([]);
  const [showVendorModal, setShowVendorModal] = useState(false);
  const [vendorModalDefaultName, setVendorModalDefaultName] = useState<string | undefined>(undefined);
  const [vendorAutoMsg, setVendorAutoMsg] = useState<string | null>(null);
  const [vendorAutoFailed, setVendorAutoFailed] = useState(false);
  const [vendorAutoCreating, setVendorAutoCreating] = useState(false);
  const [accounts, setAccounts] = useState<LedgerAccount[]>([]);
  const [refDataError, setRefDataError] = useState<string | null>(null);

  // Payment form
  const [payAmount, setPayAmount] = useState("");
  const [payDate, setPayDate] = useState(new Date().toISOString().split("T")[0]);
  const [payMethod, setPayMethod] = useState("bank_transfer");
  const [payRef, setPayRef] = useState("");

  // Edit form
  const [editVendorId, setEditVendorId] = useState("");
  const [editBillDate, setEditBillDate] = useState("");
  const [editDueDate, setEditDueDate] = useState("");
  const [editCurrency, setEditCurrency] = useState("USD");
  const [editVendorRef, setEditVendorRef] = useState("");
  const [editLines, setEditLines] = useState<EditLine[]>([]);

  async function load() {
    setLoading(true);
    setError(null);
    try {
      const r = await client.get<TVendorBillDetail>(
        `/v1/businesses/${businessId}/vendor-bills/${billId}`
      );
      setBill(r.data);
      setPayAmount(parseFloat(r.data.amount_due).toFixed(2));
    } catch {
      setError("Failed to load vendor bill.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { void load(); }, [businessId, billId]);

  useEffect(() => {
    if (!businessId || businessId === "all") return;
    setRefDataError(null);
    // `limit` is capped at 100 server-side (`parties.py`, `le=100`) — the
    // previous `limit=200` was a guaranteed 422 that the empty catch hid.
    client.get<PartySummary[]>(`/v1/businesses/${businessId}/vendors?limit=100`)
      .then((r) => setVendors(r.data))
      .catch((err: unknown) => {
        setRefDataError(
          err instanceof Error ? `Could not load vendors: ${err.message}` : "Could not load vendors."
        );
      });
    client.get<LedgerAccount[]>(`/v1/businesses/${businessId}/accounting/chart-of-accounts`)
      .then((r) => setAccounts(r.data.filter((a) =>
        a.active && (a.account_type.startsWith("expense") || a.account_type === "expense")
      )))
      .catch((err: unknown) => {
        setRefDataError(
          err instanceof Error
            ? `Could not load expense accounts: ${err.message}`
            : "Could not load expense accounts."
        );
      });
  }, [businessId, client]);

  async function handleSmartNewVendor() {
    setVendorAutoFailed(false);
    const hint = bill?.vendor_name?.trim();
    if (!hint) {
      setVendorModalDefaultName(undefined);
      setVendorAutoMsg(null);
      setShowVendorModal(true);
      return;
    }

    // If the bill already has a vendor_id, use it directly
    if (bill?.vendor_id) {
      const existing = vendors.find((v) => v.id === bill.vendor_id);
      if (existing) {
        setEditVendorId(existing.id);
        setVendorAutoMsg(`Using existing vendor: ${existing.display_name}`);
        return;
      }
    }

    // Fall back to name match
    const match = vendors.find(
      (v) => v.display_name.trim().toLowerCase() === hint.toLowerCase()
    );
    if (match) {
      setEditVendorId(match.id);
      setVendorAutoMsg(`Using existing vendor: ${match.display_name}`);
      return;
    }

    // Auto-create — stable idempotency key so re-clicks don't duplicate
    setVendorAutoCreating(true);
    setVendorAutoMsg(null);
    try {
      const r = await client.post<PartyDetail>(
        `/v1/businesses/${businessId}/vendors`,
        {
          display_name: hint,
          party_type: "organization",
          ...(bill?.inbox_sender_email ? { email: bill.inbox_sender_email } : {}),
        },
        { idempotencyKey: `vendor_bill_autocreate_${bill!.id}` }
      );
      setVendors((prev) => [r.data, ...prev]);
      setEditVendorId(r.data.id);
      setVendorAutoMsg(`Created vendor: ${r.data.display_name}`);
    } catch (err: unknown) {
      setVendorAutoFailed(true);
      setVendorAutoMsg(
        err instanceof Error
          ? `Could not create “${hint}” automatically (${err.message}). Enter the details below.`
          : `Could not create “${hint}” automatically. Enter the details below.`
      );
      setVendorModalDefaultName(hint);
      setShowVendorModal(true);
    } finally {
      setVendorAutoCreating(false);
    }
  }

  function openEdit() {
    if (!bill) return;
    setEditVendorId(bill.vendor_id);
    setEditBillDate(bill.bill_date ?? "");
    setEditDueDate(bill.due_date ?? "");
    setEditCurrency(bill.currency);
    setEditVendorRef(bill.vendor_reference ?? "");
    setEditLines(bill.lines.map((l) => ({
      description: l.description,
      quantity: parseFloat(l.quantity).toString(),
      unit_price: parseFloat(l.unit_price).toFixed(2),
      expense_account_id: l.expense_account_id ?? "",
    })));
    setVendorAutoMsg(null);
    setActionError(null);
    setModal("edit");
  }

  function updateEditLine(i: number, field: keyof EditLine, value: string) {
    setEditLines((prev) => prev.map((l, idx) => idx === i ? { ...l, [field]: value } : l));
  }

  function addEditLine() {
    setEditLines((prev) => [...prev, { description: "", quantity: "1", unit_price: "0", expense_account_id: "" }]);
  }

  function removeEditLine(i: number) {
    setEditLines((prev) => prev.filter((_, idx) => idx !== i));
  }

  const editTotal = editLines.reduce((s, l) => s + (parseFloat(l.quantity) || 0) * (parseFloat(l.unit_price) || 0), 0);

  async function doAction(path: string, body: Record<string, unknown>) {
    if (!bill) return;
    setActionBusy(true);
    setActionError(null);
    try {
      const r = await client.post<TVendorBillDetail>(
        `/v1/businesses/${businessId}/vendor-bills/${billId}/${path}`,
        { expected_version: bill.version, ...body }
      );
      setBill(r.data);
      setPayAmount(r.data.amount_due);
      setModal(null);
    } catch (err: unknown) {
      setActionError(err instanceof Error ? err.message : "Action failed.");
    } finally {
      setActionBusy(false);
    }
  }

  async function saveEdit() {
    if (!bill) return;
    const validLines = editLines.filter((l) => l.description.trim() !== "");
    if (validLines.length === 0) { setActionError("Add at least one line item."); return; }
    setActionBusy(true);
    setActionError(null);
    try {
      const r = await client.patch<TVendorBillDetail>(
        `/v1/businesses/${businessId}/vendor-bills/${billId}`,
        {
          expected_version: bill.version,
          vendor_id: editVendorId || undefined,
          bill_date: editBillDate || undefined,
          due_date: editDueDate || undefined,
          currency: editCurrency,
          vendor_reference: editVendorRef || undefined,
          lines: validLines.map((l) => ({
            description: l.description.trim(),
            quantity: l.quantity || "1",
            unit_price: l.unit_price || "0",
            expense_account_id: l.expense_account_id || null,
          })),
        }
      );
      setBill(r.data);
      setModal(null);
    } catch (err: unknown) {
      setActionError(err instanceof Error ? err.message : "Update failed.");
    } finally {
      setActionBusy(false);
    }
  }

  function glLabel(id?: string | null) {
    if (!id) return null;
    const acct = accounts.find((a) => a.id === id);
    return acct ? `${acct.account_code} · ${acct.name}` : id.slice(0, 8) + "…";
  }

  if (loading) return <Panel as="div" aria-live="polite">Loading bill…</Panel>;
  if (error || !bill) return (
    <Panel as="div">
      <p className="text-red mb-3">{error ?? "Bill not found."}</p>
      <Button variant="ghost" onClick={load}><RefreshCw size={14} /> Retry</Button>
    </Panel>
  );

  return (
    <div className="grid gap-4">
      {refDataError && (
        <div
          role="alert"
          className="p-3 rounded border border-red/30 bg-red/5 text-red text-sm"
        >
          {refDataError}
        </div>
      )}

      {/* Header */}
      <div className="flex items-start justify-between gap-4">
        <div>
          <button
            className="flex items-center gap-1.5 text-muted text-xs mb-2 hover:text-text"
            onClick={() => navigate("/bills", businessId)}
          >
            <ArrowLeft size={13} /> Back to bills
          </button>
          <div className="text-teal text-xs font-bold uppercase">{businessLabel}</div>
          <h1 className="flex items-center gap-3">
            {bill.bill_number}
            <StatusBadge status={bill.status} />
          </h1>
          <p className="text-muted leading-normal">
            {bill.vendor_name ?? "No vendor"}
            {bill.vendor_reference ? ` · Ref: ${bill.vendor_reference}` : ""}
          </p>
        </div>
        <div className="flex flex-wrap gap-2 mt-3.5">
          {bill.can_edit && (
            <Button variant="ghost" onClick={openEdit}>
              <Edit2 size={14} /> Edit
            </Button>
          )}
          {bill.can_reset_to_draft && (
            <Button variant="ghost" onClick={() => { setActionError(null); setModal("reset_to_draft"); }}>
              <RotateCcw size={14} /> Reset to Draft
            </Button>
          )}
          {bill.can_post && (
            <Button variant="primary" onClick={() => setModal("post")}>
              <CheckCircle size={14} /> Post Bill
            </Button>
          )}
          {bill.can_pay && (
            <Button variant="primary" onClick={() => { setPayAmount(parseFloat(bill.amount_due).toFixed(2)); setModal("payment"); }}>
              <CreditCard size={14} /> Record Payment
            </Button>
          )}
          {bill.can_void && (
            <Button variant="danger" onClick={() => setModal("void")}>
              <XCircle size={14} /> Void
            </Button>
          )}
        </div>
      </div>

      <div className="grid grid-cols-[minmax(0,1fr)_300px] gap-4 items-start">
        {/* Line items */}
        <Panel>
          <h2>Bill Lines</h2>
          <Table>
            <thead>
              <tr>
                <Th>#</Th>
                <Th>Description</Th>
                <Th>GL Account</Th>
                <Th className="text-right">Qty</Th>
                <Th className="text-right">Unit Price</Th>
                <Th className="text-right">Subtotal</Th>
              </tr>
            </thead>
            <tbody>
              {bill.lines.map((line) => (
                <tr key={line.id}>
                  <Td className="text-muted">{line.line_number}</Td>
                  <Td>{line.description}</Td>
                  <Td className="text-xs text-muted">{glLabel(line.expense_account_id) ?? <span className="italic opacity-50">—</span>}</Td>
                  <Td className="text-right font-mono">{fmtQty(line.quantity)}</Td>
                  <Td className="text-right font-mono">{fmt(line.unit_price, bill.currency)}</Td>
                  <Td className="text-right font-mono">{fmt(line.subtotal, bill.currency)}</Td>
                </tr>
              ))}
            </tbody>
            <tfoot>
              <tr className="border-t border-teal/20">
                <Td colSpan={5} className="text-right font-bold">Total</Td>
                <Td className="text-right font-mono font-bold text-lg">{fmt(bill.total, bill.currency)}</Td>
              </tr>
              {Number(bill.amount_paid) > 0 && (
                <tr>
                  <Td colSpan={5} className="text-right text-muted text-xs uppercase">Paid</Td>
                  <Td className="text-right font-mono text-green">{fmt(bill.amount_paid, bill.currency)}</Td>
                </tr>
              )}
              <tr>
                <Td colSpan={5} className="text-right text-xs font-bold uppercase">Amount Due</Td>
                <Td className={`text-right font-mono font-bold ${Number(bill.amount_due) > 0 ? "text-amber" : "text-green"}`}>
                  {fmt(bill.amount_due, bill.currency)}
                </Td>
              </tr>
            </tfoot>
          </Table>
        </Panel>

        {/* Sidebar */}
        <Panel>
          <h2>Bill Info</h2>
          <dl className="grid gap-2 text-sm">
            <div className="grid grid-cols-2 gap-1 items-start">
              <dt className="text-muted">Status</dt>
              <dd><StatusBadge status={bill.status} /></dd>
            </div>
            <div className="grid grid-cols-2 gap-1 items-start">
              <dt className="text-muted">Vendor</dt>
              <dd>{bill.vendor_name ?? "—"}</dd>
            </div>
            {bill.vendor_reference && (
              <div className="grid grid-cols-2 gap-1 items-start">
                <dt className="text-muted">Vendor Ref</dt>
                <dd className="truncate text-xs">{bill.vendor_reference}</dd>
              </div>
            )}
            <div className="grid grid-cols-2 gap-1 items-start">
              <dt className="text-muted">Currency</dt>
              <dd>{bill.currency}</dd>
            </div>
            <div className="grid grid-cols-2 gap-1 items-start">
              <dt className="text-muted">Bill Date</dt>
              <dd>{fmtDate(bill.bill_date)}</dd>
            </div>
            <div className="grid grid-cols-2 gap-1 items-start">
              <dt className="text-muted">Due Date</dt>
              <dd>{fmtDate(bill.due_date)}</dd>
            </div>
            {bill.journal_entry_id && (
              <div className="grid grid-cols-2 gap-1 items-start">
                <dt className="text-muted">Journal Entry</dt>
                <dd className="font-mono text-xs truncate">{bill.journal_entry_id}</dd>
              </div>
            )}
            <div className="pt-2 border-t border-line">
              <div className="flex justify-between">
                <span className="text-muted">Total</span>
                <span className="font-mono">{fmt(bill.total, bill.currency)}</span>
              </div>
              <div className="flex justify-between mt-1">
                <span className="text-muted">Paid</span>
                <span className="font-mono text-green">{fmt(bill.amount_paid, bill.currency)}</span>
              </div>
              <div className="flex justify-between mt-1 font-bold">
                <span>Amount Due</span>
                <span className={`font-mono ${Number(bill.amount_due) > 0 ? "text-amber" : "text-green"}`}>
                  {fmt(bill.amount_due, bill.currency)}
                </span>
              </div>
            </div>
          </dl>
        </Panel>
      </div>

      {/* Modals */}
      {modal && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm"
          onClick={() => !actionBusy && setModal(null)}
        >
          <div
            className={`w-full m-4 p-6 rounded-xl border border-line bg-panel shadow-xl overflow-y-auto max-h-[90vh] ${modal === "edit" ? "max-w-3xl" : "max-w-md"}`}
            onClick={(e) => e.stopPropagation()}
          >
            {modal === "edit" && (
              <>
                <h2 className="mb-4">Edit Bill</h2>
                <div className="grid grid-cols-2 gap-3 items-start mb-4">
                  <div className="grid gap-1.5 col-span-2">
                    <div className="flex items-center justify-between">
                      <label className="text-xs text-muted font-bold uppercase">Vendor</label>
                      <button
                        type="button"
                        className="flex items-center gap-1 text-xs text-teal hover:text-teal/80 disabled:opacity-40"
                        onClick={() => { setVendorAutoMsg(null); void handleSmartNewVendor(); }}
                        disabled={vendorAutoCreating}
                      >
                        {vendorAutoCreating ? "Creating…" : bill?.vendor_name ? `+ Use "${bill.vendor_name}"` : "+ New vendor"}
                      </button>
                    </div>
                    {vendorAutoMsg && (
                      <p
                        {...(vendorAutoFailed ? { role: "alert" as const } : {})}
                        className={`text-xs mb-1 ${vendorAutoFailed ? "text-red" : "text-teal"}`}
                      >
                        {vendorAutoMsg}
                      </p>
                    )}
                    <Select value={editVendorId} onChange={(e) => { setEditVendorId(e.target.value); setVendorAutoMsg(null); }}>
                      <option value="">Select vendor…</option>
                      {vendors.map((v) => (
                        <option key={v.id} value={v.id}>{v.display_name}</option>
                      ))}
                    </Select>
                  </div>
                  <div className="grid gap-1.5">
                    <label className="text-xs text-muted font-bold uppercase">Bill Date</label>
                    <Input type="date" value={editBillDate} onChange={(e) => setEditBillDate(e.target.value)}/>
                  </div>
                  <div className="grid gap-1.5">
                    <label className="text-xs text-muted font-bold uppercase">Due Date</label>
                    <Input type="date" value={editDueDate} onChange={(e) => setEditDueDate(e.target.value)}/>
                  </div>
                  <div className="grid gap-1.5">
                    <label className="text-xs text-muted font-bold uppercase">Currency</label>
                    <Select value={editCurrency} onChange={(e) => setEditCurrency(e.target.value)}>
                      <option value="USD">USD</option>
                      <option value="GBP">GBP</option>
                      <option value="EUR">EUR</option>
                      <option value="CAD">CAD</option>
                      <option value="AUD">AUD</option>
                    </Select>
                  </div>
                  <div className="grid gap-1.5">
                    <label className="text-xs text-muted font-bold uppercase">Vendor Reference</label>
                    <Input type="text" value={editVendorRef} onChange={(e) => setEditVendorRef(e.target.value)} placeholder="e.g. INV-2026-001"/>
                  </div>
                </div>

                {/* Line items */}
                <div className="mb-4">
                  <div className="flex items-center justify-between mb-2">
                    <h3 className="text-sm font-bold">Line Items</h3>
                    <Button type="button" variant="ghost" className="text-xs py-1" onClick={addEditLine}>
                      <Plus size={12} /> Add line
                    </Button>
                  </div>
                  <div className="overflow-x-auto">
                    <table className="w-full text-xs border-collapse">
                      <thead>
                        <tr>
                          <th className="p-[6px_8px] border-b border-line text-left text-muted font-bold uppercase">Description</th>
                          <th className="p-[6px_8px] border-b border-line text-left text-muted font-bold uppercase">GL Account</th>
                          <th className="p-[6px_8px] border-b border-line text-right text-muted font-bold uppercase w-16">Qty</th>
                          <th className="p-[6px_8px] border-b border-line text-right text-muted font-bold uppercase w-24">Unit Price</th>
                          <th className="p-[6px_8px] border-b border-line text-right text-muted font-bold uppercase w-24">Total</th>
                          <th className="w-6" />
                        </tr>
                      </thead>
                      <tbody>
                        {editLines.map((line, i) => {
                          const lineTotal = (parseFloat(line.quantity) || 0) * (parseFloat(line.unit_price) || 0);
                          return (
                            <tr key={i}>
                              <td className="p-[4px_6px]">
                                <Input className="w-full text-xs" value={line.description} onChange={(e) => updateEditLine(i, "description", e.target.value)} placeholder="Description"/>
                              </td>
                              <td className="p-[4px_6px]">
                                <Select className="w-full text-xs" value={line.expense_account_id} onChange={(e) => updateEditLine(i, "expense_account_id", e.target.value)}>
                                  <option value="">— None —</option>
                                  {accounts.map((a) => (
                                    <option key={a.id} value={a.id}>{a.account_code} · {a.name}</option>
                                  ))}
                                </Select>
                              </td>
                              <td className="p-[4px_6px]">
                                <Input className="w-full text-xs text-right" type="number" min="0.001" step="any" value={line.quantity} onChange={(e) => updateEditLine(i, "quantity", e.target.value)}/>
                              </td>
                              <td className="p-[4px_6px]">
                                <Input className="w-full text-xs text-right" type="number" min="0" step="any" value={line.unit_price} onChange={(e) => updateEditLine(i, "unit_price", e.target.value)}/>
                              </td>
                              <td className="p-[4px_6px] text-right font-mono">
                                {new Intl.NumberFormat("en-US", { style: "currency", currency: editCurrency }).format(lineTotal)}
                              </td>
                              <td className="p-[4px_6px] text-center">
                                {editLines.length > 1 && (
                                  <button type="button" className="text-muted hover:text-red" aria-label={line.description ? `Remove line ${line.description}` : `Remove line ${i + 1}`} onClick={() => removeEditLine(i)}><Trash2 size={12} /></button>
                                )}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                      <tfoot>
                        <tr className="border-t border-line">
                          <td colSpan={4} className="p-[6px_8px] text-right font-bold text-xs">Total</td>
                          <td className="p-[6px_8px] text-right font-mono font-bold">
                            {new Intl.NumberFormat("en-US", { style: "currency", currency: editCurrency }).format(editTotal)}
                          </td>
                          <td />
                        </tr>
                      </tfoot>
                    </table>
                  </div>
                </div>

                {actionError && <p className="text-red text-sm mb-3">{actionError}</p>}
                <div className="flex gap-2 justify-end">
                  <Button variant="ghost" onClick={() => setModal(null)} disabled={actionBusy}>Cancel</Button>
                  <Button variant="primary" onClick={saveEdit} disabled={actionBusy}>
                    {actionBusy ? "Saving…" : "Save Changes"}
                  </Button>
                </div>
              </>
            )}

            {modal === "reset_to_draft" && (
              <>
                <h2 className="mb-2">Reset to Draft</h2>
                <p className="text-muted text-sm mb-4">
                  This will cancel the posted journal entry and return the bill to draft so it can be edited and re-posted. Bills with recorded payments cannot be reset.
                </p>
                {actionError && <p className="text-red text-sm mb-3">{actionError}</p>}
                <div className="flex gap-2 justify-end">
                  <Button variant="ghost" onClick={() => setModal(null)} disabled={actionBusy}>Cancel</Button>
                  <Button variant="primary" onClick={() => doAction("reset-to-draft", {})} disabled={actionBusy}>
                    {actionBusy ? "Resetting…" : "Reset to Draft"}
                  </Button>
                </div>
              </>
            )}

            {modal === "post" && (
              <>
                <h2 className="mb-2">Post Bill</h2>
                <p className="text-muted text-sm mb-4">
                  This will record the expense and create a journal entry (Expense debit, AP credit). Use <strong>Reset to Draft</strong> if you need to make changes after posting.
                </p>
                {actionError && <p className="text-red text-sm mb-3">{actionError}</p>}
                <div className="flex gap-2 justify-end">
                  <Button variant="ghost" onClick={() => setModal(null)} disabled={actionBusy}>Cancel</Button>
                  <Button variant="primary" onClick={() => doAction("post", {})} disabled={actionBusy}>
                    {actionBusy ? "Posting…" : "Post Bill"}
                  </Button>
                </div>
              </>
            )}

            {modal === "payment" && (
              <>
                <h2 className="mb-2">Record Payment</h2>
                <p className="text-muted text-sm mb-4">Records payment made to the vendor.</p>
                <div className="grid gap-3 mb-4">
                  <div className="grid gap-1.5">
                    <label className="text-xs text-muted font-bold uppercase">Amount</label>
                    <Input type="number" value={payAmount} onChange={(e) => setPayAmount(e.target.value)} min="0.01" step="0.01"/>
                  </div>
                  <div className="grid gap-1.5">
                    <label className="text-xs text-muted font-bold uppercase">Payment Date</label>
                    <Input type="date" value={payDate} onChange={(e) => setPayDate(e.target.value)}/>
                  </div>
                  <div className="grid gap-1.5">
                    <label className="text-xs text-muted font-bold uppercase">Payment Method</label>
                    <Select value={payMethod} onChange={(e) => setPayMethod(e.target.value)}>
                      <option value="bank_transfer">Bank Transfer</option>
                      <option value="cash">Cash</option>
                      <option value="check">Check</option>
                      <option value="credit_card">Credit Card</option>
                      <option value="other">Other</option>
                    </Select>
                  </div>
                  <div className="grid gap-1.5">
                    <label className="text-xs text-muted font-bold uppercase">Reference (optional)</label>
                    <Input type="text" value={payRef} onChange={(e) => setPayRef(e.target.value)} placeholder="e.g. bank transaction ID"/>
                  </div>
                </div>
                {actionError && <p className="text-red text-sm mb-3">{actionError}</p>}
                <div className="flex gap-2 justify-end">
                  <Button variant="ghost" onClick={() => setModal(null)} disabled={actionBusy}>Cancel</Button>
                  <Button
                    variant="primary"
                    onClick={() => doAction("pay", { amount: payAmount, payment_date: payDate, payment_method: payMethod, reference: payRef || undefined })}
                    disabled={actionBusy}
                  >
                    {actionBusy ? "Recording…" : "Record Payment"}
                  </Button>
                </div>
              </>
            )}

            {modal === "void" && (
              <>
                <h2 className="mb-2">Void Bill</h2>
                <p className="text-muted text-sm mb-4">
                  This will permanently void the bill. If already posted, a reversing journal entry will be created to cancel the original. Bills with recorded payments cannot be voided.
                </p>
                {actionError && <p className="text-red text-sm mb-3">{actionError}</p>}
                <div className="flex gap-2 justify-end">
                  <Button variant="ghost" onClick={() => setModal(null)} disabled={actionBusy}>Back</Button>
                  <Button variant="danger" onClick={() => doAction("void", {})} disabled={actionBusy}>
                    {actionBusy ? "Voiding…" : "Void Bill"}
                  </Button>
                </div>
              </>
            )}
          </div>
        </div>
      )}

      {/* New Vendor Modal */}
      {showVendorModal && (
        <div
          className="fixed inset-0 z-[60] flex items-start justify-center bg-black/60 backdrop-blur-sm overflow-y-auto py-10"
          onClick={() => setShowVendorModal(false)}
        >
          <div className="w-full max-w-xl mx-4" onClick={(e) => e.stopPropagation()}>
            <div className="flex items-center justify-between mb-3 px-1">
              <h2 className="text-base font-bold">New Vendor</h2>
              <button type="button" className="text-muted hover:text-text" aria-label="Close new vendor form" onClick={() => setShowVendorModal(false)}>
                <X size={18} />
              </button>
            </div>
            <PartyForm
              role="vendor"
              businessId={businessId}
              client={client}
              defaultDisplayName={vendorModalDefaultName}
              onSuccess={(party: PartyDetail) => {
                setVendors((prev) => [party, ...prev]);
                setEditVendorId(party.id);
                setShowVendorModal(false);
                setVendorAutoMsg(`Created vendor: ${party.display_name}`);
              }}
              onCancel={() => setShowVendorModal(false)}
            />
          </div>
        </div>
      )}
    </div>
  );
}
