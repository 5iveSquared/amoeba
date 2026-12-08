"use client";

import { useEffect, useState } from "react";
import {
  AlertCircle,
  ArrowLeft,
  CheckCircle,
  FileText,
  RefreshCw,
  Send,
  ShoppingCart,
  XCircle,
} from "lucide-react";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import type { OrderDetail as TOrderDetail } from "./types";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";
import { Table, Td, Th } from "@/components/ui/Table";
import { Input } from "@/components/ui/Form";

function fmt(value: string, currency: string) {
  return new Intl.NumberFormat("en-US", { style: "currency", currency }).format(Number(value));
}

function fmtDate(value?: string | null) {
  if (!value) return "—";
  return new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric" }).format(new Date(value));
}

const STATUS_CLASS: Record<string, string> = {
  draft: "text-amber",
  quote: "text-violet",
  sent: "text-teal",
  sale: "text-green",
  cancel: "text-red",
  cancelled: "text-red",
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

type TransitionModal =
  | { type: "submit-quote" | "send" | "confirm" | "cancel" }
  | null;

export function OrderDetail({
  businessId,
  orderId,
  businessLabel,
  client,
  navigate,
}: {
  businessId: string;
  orderId: string;
  businessLabel: string;
  client: AmoebaApiClient;
  navigate: (path: string, businessId: string) => void;
}) {
  const [order, setOrder] = useState<TOrderDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [modal, setModal] = useState<TransitionModal>(null);
  const [transitioning, setTransitioning] = useState(false);
  const [transitionError, setTransitionError] = useState<string | null>(null);
  const [sendValidUntil, setSendValidUntil] = useState("");
  const [cancelReason, setCancelReason] = useState("");
  const [creatingInvoice, setCreatingInvoice] = useState(false);
  const [invoiceMsg, setInvoiceMsg] = useState<string | null>(null);

  async function load() {
    setLoading(true);
    setError(null);
    try {
      const r = await client.get<TOrderDetail>(`/v1/businesses/${businessId}/orders/${orderId}`);
      setOrder(r.data);
    } catch {
      setError("Failed to load order.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { void load(); }, [businessId, orderId]);

  async function doTransition(type: string, extra?: Record<string, unknown>) {
    if (!order) return;
    setTransitioning(true);
    setTransitionError(null);
    try {
      const path = type === "submit-quote" ? "submit-quote"
        : type === "send" ? "send"
        : type === "confirm" ? "confirm"
        : "cancel";
      const r = await client.post<TOrderDetail>(
        `/v1/businesses/${businessId}/orders/${orderId}/${path}`,
        { expected_version: order.version, ...extra }
      );
      setOrder(r.data);
      setModal(null);
    } catch (err: unknown) {
      setTransitionError(err instanceof Error ? err.message : "Action failed.");
    } finally {
      setTransitioning(false);
    }
  }

  async function createInvoice() {
    if (!order) return;
    setCreatingInvoice(true);
    setInvoiceMsg(null);
    try {
      const today = new Date().toISOString().split("T")[0];
      await client.post<unknown>(`/v1/businesses/${businessId}/invoices`, {
        order_id: orderId,
        issue_date: today,
      });
      setInvoiceMsg("Invoice created. View it in the Invoices section.");
      void load();
    } catch (err: unknown) {
      setInvoiceMsg(err instanceof Error ? err.message : "Failed to create invoice.");
    } finally {
      setCreatingInvoice(false);
    }
  }

  if (loading) return <Panel as="div" aria-live="polite">Loading order…</Panel>;
  if (error || !order) return (
    <Panel as="div">
      <p className="text-red mb-3">{error ?? "Order not found."}</p>
      <Button variant="ghost" onClick={load}><RefreshCw size={14} /> Retry</Button>
    </Panel>
  );

  const hasInvoice = order.linked_invoices.length > 0;
  const canCreateInvoice = order.status === "sale" && !hasInvoice;

  return (
    <div className="grid gap-4">
      {/* Header */}
      <div className="flex items-start justify-between gap-4">
        <div>
          <button
            className="flex items-center gap-1.5 text-muted text-xs mb-2 hover:text-text"
            onClick={() => navigate("/orders", businessId)}
          >
            <ArrowLeft size={13} /> Back to orders
          </button>
          <div className="text-teal text-xs font-bold uppercase">{businessLabel}</div>
          <h1 className="flex items-center gap-3">
            {order.order_number}
            <StatusBadge status={order.status} />
          </h1>
          <p className="text-muted leading-normal">
            {order.customer?.display_name ?? "No customer"}
            {order.currency ? ` · ${order.currency}` : ""}
          </p>
        </div>
        <div className="flex flex-wrap gap-2 mt-3.5">
          {order.can_submit_quote && (
            <Button variant="primary" onClick={() => setModal({ type: "submit-quote" })}>
              <ShoppingCart size={14} /> Submit as Quote
            </Button>
          )}
          {order.can_send && (
            <Button variant="primary" onClick={() => setModal({ type: "send" })}>
              <Send size={14} /> Send to Customer
            </Button>
          )}
          {order.can_confirm && (
            <Button variant="primary" onClick={() => doTransition("confirm")}>
              <CheckCircle size={14} /> Confirm Sale
            </Button>
          )}
          {canCreateInvoice && (
            <Button variant="primary" onClick={createInvoice} disabled={creatingInvoice}>
              <FileText size={14} /> {creatingInvoice ? "Creating…" : "Create Invoice"}
            </Button>
          )}
          {order.can_cancel && (
            <Button variant="danger" onClick={() => setModal({ type: "cancel" })}>
              <XCircle size={14} /> Cancel
            </Button>
          )}
        </div>
      </div>

      {invoiceMsg && (
        <div className={`p-3 rounded border text-sm ${invoiceMsg.startsWith("Invoice created") ? "border-green/30 bg-green/5 text-green" : "border-red/30 bg-red/5 text-red"}`}>
          {invoiceMsg}
        </div>
      )}

      <div className="grid grid-cols-[minmax(0,1fr)_320px] gap-4 items-start">
        {/* Left: lines + history */}
        <div className="grid gap-4">
          {/* Line Items */}
          <Panel>
            <h2>Line Items</h2>
            <Table>
              <thead>
                <tr>
                  <Th>#</Th>
                  <Th>Description</Th>
                  <Th className="text-right">Qty</Th>
                  <Th className="text-right">Unit Price</Th>
                  <Th className="text-right">Tax</Th>
                  <Th className="text-right">Total</Th>
                </tr>
              </thead>
              <tbody>
                {order.lines.map((line) => (
                  <tr key={line.id}>
                    <Td className="text-muted">{line.line_number}</Td>
                    <Td>{line.description}</Td>
                    <Td className="text-right font-mono">{line.quantity}</Td>
                    <Td className="text-right font-mono">{fmt(line.unit_price, order.currency)}</Td>
                    <Td className="text-right font-mono text-muted">{fmt(line.tax_amount, order.currency)}</Td>
                    <Td className="text-right font-mono">{fmt(line.total, order.currency)}</Td>
                  </tr>
                ))}
              </tbody>
              <tfoot>
                <tr>
                  <Td colSpan={5} className="text-right text-muted text-xs uppercase">Subtotal</Td>
                  <Td className="text-right font-mono">{fmt(order.subtotal, order.currency)}</Td>
                </tr>
                {Number(order.discount_total) > 0 && (
                  <tr>
                    <Td colSpan={5} className="text-right text-muted text-xs uppercase">Discount</Td>
                    <Td className="text-right font-mono text-amber">−{fmt(order.discount_total, order.currency)}</Td>
                  </tr>
                )}
                <tr>
                  <Td colSpan={5} className="text-right text-muted text-xs uppercase">Tax</Td>
                  <Td className="text-right font-mono">{fmt(order.tax_total, order.currency)}</Td>
                </tr>
                <tr className="border-t border-teal/20">
                  <Td colSpan={5} className="text-right font-bold">Total</Td>
                  <Td className="text-right font-mono font-bold text-lg">{fmt(order.total, order.currency)}</Td>
                </tr>
              </tfoot>
            </Table>
          </Panel>

          {/* Status History */}
          {order.status_history.length > 0 && (
            <Panel>
              <h2>Status History</h2>
              <div className="grid gap-2">
                {order.status_history.map((h) => (
                  <div key={h.id} className="flex items-center gap-3 py-2 pl-3 border-l border-teal/20">
                    <div className="text-muted text-xs w-32 shrink-0">{fmtDate(h.changed_at)}</div>
                    <div>
                      {h.from_status && <span className="text-muted">{h.from_status} → </span>}
                      <strong>{h.to_status}</strong>
                      {h.reason && <span className="text-muted text-xs ml-2">({h.reason})</span>}
                    </div>
                  </div>
                ))}
              </div>
            </Panel>
          )}
        </div>

        {/* Right: order info + linked invoices */}
        <div className="grid gap-4">
          <Panel>
            <h2>Order Info</h2>
            <dl className="grid gap-2 text-sm">
              <div className="grid grid-cols-2 gap-1 items-start">
                <dt className="text-muted">Customer</dt>
                <dd>{order.customer?.display_name ?? "—"}</dd>
              </div>
              <div className="grid grid-cols-2 gap-1 items-start">
                <dt className="text-muted">Status</dt>
                <dd><StatusBadge status={order.status} /></dd>
              </div>
              <div className="grid grid-cols-2 gap-1 items-start">
                <dt className="text-muted">Currency</dt>
                <dd>{order.currency}</dd>
              </div>
              {order.quote_valid_until && (
                <div className="grid grid-cols-2 gap-1 items-start">
                  <dt className="text-muted">Quote valid until</dt>
                  <dd>{fmtDate(order.quote_valid_until)}</dd>
                </div>
              )}
              {order.sent_at && (
                <div className="grid grid-cols-2 gap-1 items-start">
                  <dt className="text-muted">Sent at</dt>
                  <dd>{fmtDate(order.sent_at)}</dd>
                </div>
              )}
              {order.confirmed_at && (
                <div className="grid grid-cols-2 gap-1 items-start">
                  <dt className="text-muted">Confirmed</dt>
                  <dd>{fmtDate(order.confirmed_at)}</dd>
                </div>
              )}
              {order.notes && (
                <div className="grid gap-1 col-span-2">
                  <dt className="text-muted">Notes</dt>
                  <dd className="text-sm leading-normal">{order.notes}</dd>
                </div>
              )}
            </dl>
          </Panel>

          {/* Linked Invoices */}
          <Panel>
            <h2>Invoices</h2>
            {order.linked_invoices.length === 0 ? (
              <p className="text-muted text-sm">
                {order.status === "sale"
                  ? "No invoice yet. Click 'Create Invoice' to generate one."
                  : "Invoices are created once the order is confirmed as a sale."}
              </p>
            ) : (
              <div className="grid gap-2">
                {order.linked_invoices.map((inv) => (
                  <button
                    key={inv.id}
                    className="flex items-center justify-between gap-3 p-3 rounded border border-line hover:border-teal/30 hover:bg-teal/5 text-left"
                    onClick={() => navigate(`/invoices/${inv.id}`, businessId)}
                  >
                    <span className="font-mono text-sm">{inv.invoice_number}</span>
                    <div className="flex items-center gap-2 text-xs">
                      <StatusBadge status={inv.status} />
                      <span className="font-mono">{fmt(inv.total, inv.currency)}</span>
                    </div>
                  </button>
                ))}
              </div>
            )}
          </Panel>
        </div>
      </div>

      {/* Transition modals */}
      {modal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm" onClick={() => !transitioning && setModal(null)}>
          <div className="w-full max-w-md m-4 p-6 rounded-xl border border-line bg-panel shadow-xl" onClick={e => e.stopPropagation()}>
            {modal.type === "submit-quote" && (
              <>
                <h2 className="mb-2">Submit as Quote</h2>
                <p className="text-muted text-sm mb-4">Lock this draft and convert it into a formal quote ready to send.</p>
                {transitionError && <p className="text-red text-sm mb-3">{transitionError}</p>}
                <div className="flex gap-2 justify-end">
                  <Button variant="ghost" onClick={() => setModal(null)} disabled={transitioning}>Cancel</Button>
                  <Button variant="primary" onClick={() => doTransition("submit-quote")} disabled={transitioning}>
                    {transitioning ? "Submitting…" : "Submit Quote"}
                  </Button>
                </div>
              </>
            )}
            {modal.type === "send" && (
              <>
                <h2 className="mb-2">Send to Customer</h2>
                <p className="text-muted text-sm mb-4">
                  Mark this quote as sent.{order.customer?.display_name ? ` Customer: ${order.customer.display_name}.` : ""}
                </p>
                <div className="grid gap-1.5 mb-4">
                  <label className="text-xs text-muted font-bold uppercase">Quote valid until (optional)</label>
                  <Input type="date" value={sendValidUntil} onChange={e => setSendValidUntil(e.target.value)}/>
                </div>
                {transitionError && <p className="text-red text-sm mb-3">{transitionError}</p>}
                <div className="flex gap-2 justify-end">
                  <Button variant="ghost" onClick={() => setModal(null)} disabled={transitioning}>Cancel</Button>
                  <Button variant="primary" onClick={() => doTransition("send", sendValidUntil ? { quote_valid_until: sendValidUntil } : {})} disabled={transitioning}>
                    {transitioning ? "Sending…" : "Mark as Sent"}
                  </Button>
                </div>
              </>
            )}
            {modal.type === "cancel" && (
              <>
                <h2 className="mb-2">Cancel Order</h2>
                <p className="text-muted text-sm mb-4">This will cancel the order. This action cannot be undone.</p>
                <div className="grid gap-1.5 mb-4">
                  <label className="text-xs text-muted font-bold uppercase">Reason (optional)</label>
                  <Input type="text" value={cancelReason} onChange={e => setCancelReason(e.target.value)} placeholder="Reason for cancellation…"/>
                </div>
                {transitionError && <p className="text-red text-sm mb-3">{transitionError}</p>}
                <div className="flex gap-2 justify-end">
                  <Button variant="ghost" onClick={() => setModal(null)} disabled={transitioning}>Back</Button>
                  <Button variant="danger" onClick={() => doTransition("cancel", cancelReason ? { reason: cancelReason } : {})} disabled={transitioning}>
                    {transitioning ? "Cancelling…" : "Cancel Order"}
                  </Button>
                </div>
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
