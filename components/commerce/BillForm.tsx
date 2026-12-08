"use client";

import { useEffect, useState } from "react";
import { Plus, Trash2, UserPlus, X } from "lucide-react";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import { PartyForm } from "./PartyForm";
import type { LedgerAccount, PartySummary, PartyDetail } from "./types";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";
import { Input, Select } from "@/components/ui/Form";

type VendorBillDetail = {
  id: string;
  bill_number: string;
  vendor_id: string;
  vendor_name?: string | null;
  status: string;
  bill_date?: string | null;
  due_date?: string | null;
  currency: string;
  total: string;
  amount_due: string;
  amount_paid: string;
  vendor_reference?: string | null;
  journal_entry_id?: string | null;
  lines: {
    id: string;
    line_number: number;
    description: string;
    quantity: string;
    unit_price: string;
    subtotal: string;
  }[];
  can_post: boolean;
  can_pay: boolean;
  can_void: boolean;
  created_at: string;
};

type BillLineState = {
  description: string;
  quantity: string;
  unit_price: string;
  expense_account_id: string;
};

export function BillForm({
  businessId,
  client,
  defaultVendorId,
  onSuccess,
  onCancel,
}: {
  businessId: string;
  client: AmoebaApiClient;
  defaultVendorId?: string;
  onSuccess: (bill: VendorBillDetail) => void;
  onCancel: () => void;
}) {
  const [vendors, setVendors] = useState<PartySummary[]>([]);
  const [accounts, setAccounts] = useState<LedgerAccount[]>([]);
  const [vendorId, setVendorId] = useState(defaultVendorId ?? "");
  const [billDate, setBillDate] = useState("");
  const [dueDate, setDueDate] = useState("");
  const [currency, setCurrency] = useState("USD");
  const [vendorReference, setVendorReference] = useState("");
  const [lines, setLines] = useState<BillLineState[]>([
    { description: "", quantity: "1", unit_price: "0", expense_account_id: "" },
  ]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [showVendorModal, setShowVendorModal] = useState(false);
  const [refDataError, setRefDataError] = useState<string | null>(null);

  useEffect(() => {
    if (businessId === "all") return;
    setRefDataError(null);
    // `limit` is capped at 100 server-side (`parties.py`, `le=100`) — the
    // previous `limit=200` was a guaranteed 422 that the empty catch hid.
    client
      .get<PartySummary[]>(`/v1/businesses/${businessId}/vendors?limit=100`)
      .then((r) => {
        setVendors(r.data);
        if (defaultVendorId && r.data.some((v) => v.id === defaultVendorId)) {
          setVendorId(defaultVendorId);
        }
      })
      .catch((err: unknown) => {
        setRefDataError(
          err instanceof Error ? `Could not load vendors: ${err.message}` : "Could not load vendors."
        );
      });
    client
      .get<LedgerAccount[]>(`/v1/businesses/${businessId}/accounting/chart-of-accounts`)
      .then((r) => setAccounts(r.data.filter((a) => a.active && a.account_type.startsWith("expense"))))
      .catch((err: unknown) => {
        setRefDataError(
          err instanceof Error
            ? `Could not load expense accounts: ${err.message}`
            : "Could not load expense accounts."
        );
      });
  }, [businessId, client, defaultVendorId]);

  function handleVendorCreated(party: PartyDetail) {
    setVendors((prev) => [party, ...prev]);
    setVendorId(party.id);
    setShowVendorModal(false);
  }

  function addLine() {
    setLines((prev) => [
      ...prev,
      { description: "", quantity: "1", unit_price: "0", expense_account_id: "" },
    ]);
  }

  function removeLine(index: number) {
    setLines((prev) => prev.filter((_, i) => i !== index));
  }

  function updateLine(index: number, field: keyof BillLineState, value: string) {
    setLines((prev) =>
      prev.map((l, i) => (i === index ? { ...l, [field]: value } : l))
    );
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!vendorId) {
      setError("Select a vendor.");
      return;
    }
    const validLines = lines.filter((l) => l.description.trim() !== "");
    if (validLines.length === 0) {
      setError("Add at least one line item.");
      return;
    }
    setSaving(true);
    setError(null);
    try {
      const result = await client.post<VendorBillDetail>(
        `/v1/businesses/${businessId}/vendor-bills`,
        {
          vendor_id: vendorId,
          bill_date: billDate || undefined,
          due_date: dueDate || undefined,
          currency,
          vendor_reference: vendorReference.trim() || undefined,
          lines: validLines.map((l) => ({
            description: l.description.trim(),
            quantity: l.quantity || "1",
            unit_price: l.unit_price || "0",
            expense_account_id: l.expense_account_id || null,
          })),
        }
      );
      onSuccess(result.data);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to create bill.");
    } finally {
      setSaving(false);
    }
  }

  const fmt = (n: number) =>
    new Intl.NumberFormat("en-US", { style: "currency", currency }).format(n);

  const grandTotal = lines.reduce(
    (sum, l) => sum + (parseFloat(l.quantity) || 0) * (parseFloat(l.unit_price) || 0),
    0
  );

  return (
    <>
      <form onSubmit={handleSubmit} className="grid gap-4 max-w-[820px]">
        {error && (
          <div className="p-3 rounded border border-red/30 bg-red/5 text-red text-sm">
            {error}
          </div>
        )}

        {refDataError && (
          <div
            role="alert"
            className="p-3 rounded border border-red/30 bg-red/5 text-red text-sm"
          >
            {refDataError}
          </div>
        )}

        {/* Bill Details */}
        <Panel as="div" className="grid gap-4">
          <h2 className="m-0">Bill Details</h2>
          <div className="grid grid-cols-2 gap-4 items-start">

            {/* Vendor */}
            <div className="grid gap-1.5">
              <div className="flex items-center justify-between">
                <label className="text-xs text-muted font-bold uppercase">Vendor *</label>
                <button
                  type="button"
                  className="flex items-center gap-1 text-xs text-teal hover:text-teal/80 transition-colors"
                  onClick={() => setShowVendorModal(true)}
                >
                  <UserPlus size={11} /> New vendor
                </button>
              </div>
              <Select
                value={vendorId}
                onChange={(e) => setVendorId(e.target.value)}
                required
              >
                <option value="">Select vendor…</option>
                {vendors.map((v) => (
                  <option key={v.id} value={v.id}>
                    {v.display_name}
                  </option>
                ))}
              </Select>
            </div>

            {/* Currency */}
            <div className="grid gap-1.5">
              <label className="text-xs text-muted font-bold uppercase">Currency</label>
              <Select
                value={currency}
                onChange={(e) => setCurrency(e.target.value)}
              >
                <option value="USD">USD</option>
                <option value="GBP">GBP</option>
                <option value="EUR">EUR</option>
                <option value="CAD">CAD</option>
                <option value="AUD">AUD</option>
              </Select>
            </div>

            {/* Bill Date */}
            <div className="grid gap-1.5">
              <label className="text-xs text-muted font-bold uppercase">Bill Date</label>
              <Input
                type="date"
                value={billDate}
                onChange={(e) => setBillDate(e.target.value)}
              />
            </div>

            {/* Due Date */}
            <div className="grid gap-1.5">
              <label className="text-xs text-muted font-bold uppercase">Due Date</label>
              <Input
                type="date"
                value={dueDate}
                onChange={(e) => setDueDate(e.target.value)}
              />
            </div>

            {/* Vendor Reference */}
            <div className="grid gap-1.5 col-span-2">
              <label className="text-xs text-muted font-bold uppercase">Vendor Reference</label>
              <Input
                type="text"
                value={vendorReference}
                onChange={(e) => setVendorReference(e.target.value)}
                placeholder="Vendor invoice number…"
              />
            </div>
          </div>
        </Panel>

        {/* Line Items */}
        <Panel as="div" className="grid gap-3">
          <h2 className="m-0">Line Items</h2>
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-sm">
              <thead>
                <tr>
                  <th className="p-[8px_10px] border-b border-line text-left text-muted text-xs font-bold uppercase">Description</th>
                  <th className="p-[8px_10px] border-b border-line text-left text-muted text-xs font-bold uppercase">GL Account</th>
                  <th className="p-[8px_10px] border-b border-line text-right text-muted text-xs font-bold uppercase w-20">Qty</th>
                  <th className="p-[8px_10px] border-b border-line text-right text-muted text-xs font-bold uppercase w-28">Unit Price</th>
                  <th className="p-[8px_10px] border-b border-line text-right text-muted text-xs font-bold uppercase w-28">Line Total</th>
                  <th className="p-[8px_10px] border-b border-line w-10" />
                </tr>
              </thead>
              <tbody>
                {lines.map((line, i) => {
                  const lineTotal = (parseFloat(line.quantity) || 0) * (parseFloat(line.unit_price) || 0);
                  return (
                    <tr key={i}>
                      <td className="p-[6px_10px]">
                        <Input
                          className="w-full"
                          type="text"
                          value={line.description}
                          onChange={(e) => updateLine(i, "description", e.target.value)}
                          placeholder="Description of goods or services"
                        />
                      </td>
                      <td className="p-[6px_10px]">
                        <Select
                          className="w-full text-xs"
                          value={line.expense_account_id}
                          onChange={(e) => updateLine(i, "expense_account_id", e.target.value)}
                        >
                          <option value="">— None —</option>
                          {accounts.map((a) => (
                            <option key={a.id} value={a.id}>{a.account_code} · {a.name}</option>
                          ))}
                        </Select>
                      </td>
                      <td className="p-[6px_10px]">
                        <Input
                          className="w-full text-right"
                          type="number"
                          min="0.001"
                          step="any"
                          value={line.quantity}
                          onChange={(e) => updateLine(i, "quantity", e.target.value)}
                        />
                      </td>
                      <td className="p-[6px_10px]">
                        <Input
                          className="w-full text-right"
                          type="number"
                          min="0"
                          step="any"
                          value={line.unit_price}
                          onChange={(e) => updateLine(i, "unit_price", e.target.value)}
                        />
                      </td>
                      <td className="p-[6px_10px] text-right font-mono">{fmt(lineTotal)}</td>
                      <td className="p-[6px_10px] text-center">
                        {lines.length > 1 && (
                          <button
                            type="button"
                            className="text-muted hover:text-red"
                            onClick={() => removeLine(i)}
                            aria-label="Remove line"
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

          <div className="border-t border-line pt-3 grid gap-1 text-sm">
            <div className="flex justify-between font-medium">
              <span>Total (excl. tax)</span>
              <span className="font-mono">{fmt(grandTotal)}</span>
            </div>
          </div>
        </Panel>

        {/* Actions */}
        <div className="flex gap-3 justify-end">
          <Button type="button" variant="ghost" onClick={onCancel} disabled={saving}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" disabled={saving}>
            {saving ? "Creating…" : "Create Bill"}
          </Button>
        </div>
      </form>

      {/* New Vendor Modal */}
      {showVendorModal && (
        <div
          className="fixed inset-0 z-50 flex items-start justify-center bg-black/60 backdrop-blur-sm overflow-y-auto py-10"
          onClick={() => setShowVendorModal(false)}
        >
          <div
            className="w-full max-w-xl mx-4"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between mb-3 px-1">
              <h2 className="text-base font-bold">New Vendor</h2>
              <button
                type="button"
                className="text-muted hover:text-text"
                aria-label="Close new vendor form"
                onClick={() => setShowVendorModal(false)}
              >
                <X size={18} />
              </button>
            </div>
            <PartyForm
              role="vendor"
              businessId={businessId}
              client={client}
              onSuccess={handleVendorCreated}
              onCancel={() => setShowVendorModal(false)}
            />
          </div>
        </div>
      )}
    </>
  );
}
