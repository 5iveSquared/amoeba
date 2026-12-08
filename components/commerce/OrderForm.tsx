"use client";

import { useCallback, useEffect, useState } from "react";
import { CalendarDays, Package, Plus, RefreshCw, Trash2 } from "lucide-react";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import type { DraftLineInput, OrderDetail, PartySummary, ProductSummary } from "./types";
import { CustomerDrawer } from "./CustomerDrawer";
import { ProductDrawer } from "./ProductDrawer";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";
import { Input, Select } from "@/components/ui/Form";

type LineState = {
  type: "text" | "catalog";
  product_id?: string;
  description: string;
  quantity: string;
  unit_price: string;
  discount_amount: string;
};

export function OrderForm({
  businessId,
  client,
  onSuccess,
  onCancel,
  navigate,
}: {
  businessId: string;
  client: AmoebaApiClient;
  onSuccess: (order: OrderDetail) => void;
  onCancel: () => void;
  navigate: (path: string, businessId: string) => void;
}) {
  const [customers, setCustomers] = useState<PartySummary[]>([]);
  const [customersLoading, setCustomersLoading] = useState(businessId !== "all");
  const [customersError, setCustomersError] = useState<string | null>(null);
  const [customerId, setCustomerId] = useState("");
  const [currency, setCurrency] = useState("USD");
  const [notes, setNotes] = useState("");
  const [quoteValidUntil, setQuoteValidUntil] = useState("");
  const [lines, setLines] = useState<LineState[]>([
    { type: "text", description: "", quantity: "1", unit_price: "0", discount_amount: "0" },
  ]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [customerDrawerOpen, setCustomerDrawerOpen] = useState(false);
  const [productDrawerOpen, setProductDrawerOpen] = useState(false);

  // `/customers` is the mounted route — `parties.py` is a factory consumed by
  // customers.py/vendors.py and is never mounted at `/parties`. `limit` is
  // capped at 100 server-side (`le=100`); anything higher is a 422.
  const loadCustomers = useCallback(async () => {
    if (businessId === "all") return;
    setCustomersLoading(true);
    setCustomersError(null);
    try {
      const r = await client.get<PartySummary[]>(
        `/v1/businesses/${businessId}/customers?limit=100`
      );
      setCustomers(r.data);
    } catch (err: unknown) {
      setCustomers([]);
      setCustomersError(
        err instanceof Error ? `Could not load customers: ${err.message}` : "Could not load customers."
      );
    } finally {
      setCustomersLoading(false);
    }
  }, [businessId, client]);

  useEffect(() => {
    void loadCustomers();
  }, [loadCustomers]);

  function addTextLine() {
    setLines((prev) => [
      ...prev,
      { type: "text", description: "", quantity: "1", unit_price: "0", discount_amount: "0" },
    ]);
  }

  function removeLine(index: number) {
    setLines((prev) => prev.filter((_, i) => i !== index));
  }

  function updateLine(index: number, field: keyof LineState, value: string) {
    setLines((prev) => prev.map((l, i) => (i === index ? { ...l, [field]: value } : l)));
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!customerId) {
      setError("Select a customer.");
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
      const payload = {
        customer_id: customerId,
        currency,
        notes: notes.trim() || undefined,
        quote_valid_until: quoteValidUntil || undefined,
        lines: validLines.map((l): DraftLineInput => ({
          product_id: l.product_id ?? undefined,
          description: l.description.trim(),
          quantity: l.quantity || "1",
          unit_price: l.unit_price || "0",
          discount_amount: l.discount_amount || "0",
        })),
      };
      const key = `order-${Date.now()}-${Math.random().toString(36).slice(2)}`;
      const result = await client.post<OrderDetail>(
        `/v1/businesses/${businessId}/orders`,
        payload,
        { idempotencyKey: key }
      );
      onSuccess(result.data);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to create order.";
      setError(msg);
    } finally {
      setSaving(false);
    }
  }

  const fmt = (n: number) =>
    new Intl.NumberFormat("en-US", { style: "currency", currency }).format(n);

  const subtotal = lines.reduce((sum, l) => {
    return sum + (parseFloat(l.quantity) || 0) * (parseFloat(l.unit_price) || 0);
  }, 0);

  const totalDiscounts = lines.reduce((sum, l) => {
    return sum + (parseFloat(l.discount_amount) || 0);
  }, 0);

  const grandTotal = Math.max(0, subtotal - totalDiscounts);

  return (
    <>
      <form onSubmit={handleSubmit} className="grid gap-4 max-w-[820px]">
        {error && (
          <div className="p-3 rounded border border-red/30 bg-red/5 text-red text-sm">{error}</div>
        )}

        {/* ── Panel 1: Quote Details ─────────────────────────────────────── */}
        <Panel as="div" className="grid gap-4">
          <h2 className="m-0">Quote Details</h2>
          <div className="grid grid-cols-2 gap-4 items-start">

            {/* Customer */}
            <div className="grid gap-1.5">
              <label className="text-xs text-muted font-bold uppercase">Customer *</label>
              <div className="flex items-center gap-2">
                <Select
                  className="flex-1 min-w-0"
                  value={customerId}
                  onChange={(e) => setCustomerId(e.target.value)}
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
                  {customers.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.display_name}
                    </option>
                  ))}
                </Select>
                <Button
                  type="button"
                  variant="ghost" className="text-xs shrink-0"
                  onClick={() => setCustomerDrawerOpen(true)}
                >
                  <Plus size={12} />
                  New
                </Button>
              </div>
              {customersError && (
                <div
                  role="alert"
                  className="flex items-center gap-2 text-xs text-red"
                >
                  <span>Could not load customers.</span>
                  <Button
                    type="button"
                    variant="ghost" className="text-xs"
                    onClick={() => void loadCustomers()}
                  >
                    <RefreshCw size={11} />
                    Retry
                  </Button>
                </div>
              )}
              {!customersError && !customersLoading && customers.length === 0 && (
                <p className="text-xs text-muted m-0">
                  No customers yet — use “New” to add one.
                </p>
              )}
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

            {/* Quote valid until */}
            <div className="grid gap-1.5">
              <label className="text-xs text-muted font-bold uppercase">Quote valid until</label>
              <div className="relative flex items-center">
                <span className="absolute left-3 text-muted pointer-events-none">
                  <CalendarDays size={14} />
                </span>
                <Input
                  type="date"
                  className="pl-9 w-full"
                  value={quoteValidUntil}
                  onChange={(e) => setQuoteValidUntil(e.target.value)}
                />
              </div>
            </div>

            {/* Notes */}
            <div className="grid gap-1.5">
              <label className="text-xs text-muted font-bold uppercase">Notes</label>
              <Input
                type="text"
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
                placeholder="Internal notes…"
              />
            </div>
          </div>
        </Panel>

        {/* ── Panel 2: Line Items ────────────────────────────────────────── */}
        <Panel as="div" className="grid gap-3">
          <h2 className="m-0">Line Items</h2>

          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-sm">
              <thead>
                <tr>
                  <th className="p-[8px_10px] border-b border-line text-left text-muted text-xs font-bold uppercase">
                    Description / Product
                  </th>
                  <th className="p-[8px_10px] border-b border-line text-right text-muted text-xs font-bold uppercase w-20">
                    Qty
                  </th>
                  <th className="p-[8px_10px] border-b border-line text-right text-muted text-xs font-bold uppercase w-28">
                    Unit Price
                  </th>
                  <th className="p-[8px_10px] border-b border-line text-right text-muted text-xs font-bold uppercase w-24">
                    Discount
                  </th>
                  <th className="p-[8px_10px] border-b border-line text-right text-muted text-xs font-bold uppercase w-28">
                    Line Total
                  </th>
                  <th className="p-[8px_10px] border-b border-line w-10" />
                </tr>
              </thead>
              <tbody>
                {lines.map((line, i) => {
                  const lineTotal = Math.max(
                    0,
                    (parseFloat(line.quantity) || 0) * (parseFloat(line.unit_price) || 0) -
                      (parseFloat(line.discount_amount) || 0)
                  );
                  const showRemove = lines.length > 1 || line.type === "catalog";
                  return (
                    <tr key={i}>
                      {/* Description / Product */}
                      <td className="p-[6px_10px]">
                        {line.type === "text" ? (
                          <Input
                            className="w-full"
                            type="text"
                            value={line.description}
                            onChange={(e) => updateLine(i, "description", e.target.value)}
                            placeholder="Description of goods or services"
                          />
                        ) : (
                          <div className="flex items-center gap-1.5 px-2 py-1.5 rounded bg-surface-raised text-sm">
                            <Package size={13} className="text-muted shrink-0" />
                            <span className="font-medium truncate">{line.description}</span>
                          </div>
                        )}
                      </td>

                      {/* Qty */}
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

                      {/* Unit Price */}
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

                      {/* Discount */}
                      <td className="p-[6px_10px]">
                        <Input
                          className="w-full text-right"
                          type="number"
                          min="0"
                          step="any"
                          value={line.discount_amount}
                          onChange={(e) => updateLine(i, "discount_amount", e.target.value)}
                        />
                      </td>

                      {/* Line Total */}
                      <td className="p-[6px_10px] text-right font-mono">{fmt(lineTotal)}</td>

                      {/* Remove */}
                      <td className="p-[6px_10px] text-center">
                        {showRemove && (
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

          {/* Add line buttons */}
          <div className="flex items-center gap-3">
            <Button
              type="button"
              variant="ghost" className="text-xs"
              onClick={() => setProductDrawerOpen(true)}
            >
              <Package size={13} />
              Add from catalog
            </Button>
            <Button type="button" variant="ghost" className="text-xs" onClick={addTextLine}>
              <Plus size={13} />
              Add text line
            </Button>
          </div>

          {/* Totals footer */}
          <div className="border-t border-line pt-3 grid gap-1 text-sm">
            <div className="flex justify-between">
              <span className="text-muted">Subtotal</span>
              <span className="font-mono">{fmt(subtotal)}</span>
            </div>
            {totalDiscounts > 0 && (
              <div className="flex justify-between">
                <span className="text-muted">Discounts</span>
                <span className="font-mono text-red">−{fmt(totalDiscounts)}</span>
              </div>
            )}
            <div className="flex justify-between font-medium">
              <span>Total (excl. tax)</span>
              <span className="font-mono">{fmt(grandTotal)}</span>
            </div>
          </div>
        </Panel>

        {/* ── Form actions ───────────────────────────────────────────────── */}
        <div className="flex gap-3 justify-end">
          <Button
            type="button"
            variant="ghost"
            onClick={onCancel}
            disabled={saving}
          >
            Cancel
          </Button>
          <Button type="submit" variant="primary" disabled={saving}>
            {saving ? "Creating…" : "Create Quote"}
          </Button>
        </div>
      </form>

      {/* ── Drawers (siblings of the form, not nested inside it) ──────── */}
      <CustomerDrawer
        open={customerDrawerOpen}
        onClose={() => setCustomerDrawerOpen(false)}
        businessId={businessId}
        businessLabel=""
        client={client}
        onSuccess={(party) => {
          setCustomers((prev) => [...prev, party]);
          setCustomerId(party.id);
          setCustomerDrawerOpen(false);
        }}
      />

      <ProductDrawer
        open={productDrawerOpen}
        onClose={() => setProductDrawerOpen(false)}
        businessId={businessId}
        client={client}
        onSelect={(product: ProductSummary) => {
          setLines((prev) => [
            ...prev,
            {
              type: "catalog",
              product_id: product.id,
              description: product.name,
              quantity: "1",
              unit_price: "0",
              discount_amount: "0",
            },
          ]);
          setProductDrawerOpen(false);
        }}
        onCreateNew={() => {
          navigate("/products/new", businessId);
        }}
      />
    </>
  );
}
