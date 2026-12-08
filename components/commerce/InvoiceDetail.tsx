"use client";

import { useEffect, useState } from "react";
import {
  ArrowLeft,
  CheckCircle,
  CreditCard,
  RefreshCw,
  Send,
  XCircle,
} from "lucide-react";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import type { InvoiceDetail as TInvoiceDetail } from "./types";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";
import { Table, Td, Th } from "@/components/ui/Table";
import { Input, Select } from "@/components/ui/Form";

function fmt(value: string, currency: string) {
  return new Intl.NumberFormat("en-US", { style: "currency", currency }).format(Number(value));
}

function fmtDate(value?: string | null) {
  if (!value) return "—";
  return new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric" }).format(new Date(value));
}

const STATUS_CLASS: Record<string, string> = {
  draft: "text-amber",
  posted: "text-violet",
  paid: "text-green",
  cancelled: "text-red",
  cancel: "text-red",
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

type ModalType = "post" | "send" | "payment" | "void" | null;

export function InvoiceDetail({
  businessId,
  invoiceId,
  businessLabel,
  client,
  navigate,
}: {
  businessId: string;
  invoiceId: string;
  businessLabel: string;
  client: AmoebaApiClient;
  navigate: (path: string, businessId: string) => void;
}) {
  const [invoice, setInvoice] = useState<TInvoiceDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [modal, setModal] = useState<ModalType>(null);
  const [actionBusy, setActionBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [gmailConnected, setGmailConnected] = useState<boolean | null>(null);

  // Payment form state
  const [payAmount, setPayAmount] = useState("");
  const [payDate, setPayDate] = useState(new Date().toISOString().split("T")[0]);
  const [payMethod, setPayMethod] = useState("bank_transfer");
  const [payRef, setPayRef] = useState("");

  async function load() {
    setLoading(true);
    setError(null);
    try {
      const r = await client.get<TInvoiceDetail>(`/v1/businesses/${businessId}/invoices/${invoiceId}`);
      setInvoice(r.data);
      setPayAmount(r.data.amount_due);
      client
        .get<{ id: string } | null>(`/v1/businesses/${businessId}/connectors/gmail`)
        .then(gr => setGmailConnected(gr.data !== null))
        .catch(() => setGmailConnected(false));
    } catch {
      setError("Failed to load invoice.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { void load(); }, [businessId, invoiceId]);

  async function doAction(path: string, body: Record<string, unknown>) {
    if (!invoice) return;
    setActionBusy(true);
    setActionError(null);
    try {
      const r = await client.post<TInvoiceDetail>(
        `/v1/businesses/${businessId}/invoices/${invoiceId}/${path}`,
        { expected_version: invoice.version, ...body }
      );
      setInvoice(r.data);
      setPayAmount(r.data.amount_due);
      setModal(null);
    } catch (err: unknown) {
      setActionError(err instanceof Error ? err.message : "Action failed.");
    } finally {
      setActionBusy(false);
    }
  }

  if (loading) return <Panel as="div" aria-live="polite">Loading invoice…</Panel>;
  if (error || !invoice) return (
    <Panel as="div">
      <p className="text-red mb-3">{error ?? "Invoice not found."}</p>
      <Button variant="ghost" onClick={load}><RefreshCw size={14} /> Retry</Button>
    </Panel>
  );

  return (
    <div className="grid gap-4">
      {/* Header */}
      <div className="flex items-start justify-between gap-4">
        <div>
          <button
            className="flex items-center gap-1.5 text-muted text-xs mb-2 hover:text-text"
            onClick={() => navigate("/invoices", businessId)}
          >
            <ArrowLeft size={13} /> Back to invoices
          </button>
          <div className="text-teal text-xs font-bold uppercase">{businessLabel}</div>
          <h1 className="flex items-center gap-3">
            {invoice.invoice_number}
            <StatusBadge status={invoice.status} />
          </h1>
          <p className="text-muted leading-normal">
            {invoice.customer_name ?? "No customer"}
            {invoice.order_number ? ` · Order ${invoice.order_number}` : ""}
          </p>
        </div>
        <div className="flex flex-wrap gap-2 mt-3.5">
          {invoice.can_post && (
            <Button variant="primary" onClick={() => setModal("post")}>
              <CheckCircle size={14} /> Finalize (Post)
            </Button>
          )}
          {invoice.can_send && (
            <Button variant="ghost" onClick={() => doAction("send", {})}>
              <Send size={14} /> Mark as Sent
            </Button>
          )}
          {gmailConnected === false && invoice.can_send && (
            <p className="text-xs text-muted mt-1">
              Connect Gmail in Finance &gt; Gmail to send via email.
            </p>
          )}
          {gmailConnected === true && invoice.sent_at && (
            <p className="text-xs text-muted mt-1">
              Sent via Gmail · {new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric" }).format(new Date(invoice.sent_at))}
            </p>
          )}
          {invoice.can_record_payment && (
            <Button variant="primary" onClick={() => setModal("payment")}>
              <CreditCard size={14} /> Record Payment
            </Button>
          )}
          {invoice.can_void && (
            <Button variant="danger" onClick={() => setModal("void")}>
              <XCircle size={14} /> Void
            </Button>
          )}
          {invoice.order_id && (
            <Button variant="ghost" onClick={() => navigate(`/orders/${invoice.order_id}`, businessId)}>
              View Order
            </Button>
          )}
        </div>
      </div>

      <div className="grid grid-cols-[minmax(0,1fr)_300px] gap-4 items-start">
        {/* Lines */}
        <Panel>
          <h2>Invoice Lines</h2>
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
              {invoice.lines.map((line) => (
                <tr key={line.id}>
                  <Td className="text-muted">{line.line_number}</Td>
                  <Td>{line.description}</Td>
                  <Td className="text-right font-mono">{line.quantity}</Td>
                  <Td className="text-right font-mono">{fmt(line.unit_price, invoice.currency)}</Td>
                  <Td className="text-right font-mono text-muted">{fmt(line.tax_amount, invoice.currency)}</Td>
                  <Td className="text-right font-mono">{fmt(line.total, invoice.currency)}</Td>
                </tr>
              ))}
            </tbody>
            <tfoot>
              <tr>
                <Td colSpan={5} className="text-right text-muted text-xs uppercase">Subtotal</Td>
                <Td className="text-right font-mono">{fmt(invoice.subtotal, invoice.currency)}</Td>
              </tr>
              <tr>
                <Td colSpan={5} className="text-right text-muted text-xs uppercase">Tax</Td>
                <Td className="text-right font-mono">{fmt(invoice.tax_total, invoice.currency)}</Td>
              </tr>
              <tr className="border-t border-teal/20">
                <Td colSpan={5} className="text-right font-bold">Total</Td>
                <Td className="text-right font-mono font-bold text-lg">{fmt(invoice.total, invoice.currency)}</Td>
              </tr>
              {Number(invoice.amount_paid) > 0 && (
                <tr>
                  <Td colSpan={5} className="text-right text-muted text-xs uppercase">Paid</Td>
                  <Td className="text-right font-mono text-green">{fmt(invoice.amount_paid, invoice.currency)}</Td>
                </tr>
              )}
              <tr>
                <Td colSpan={5} className="text-right text-xs font-bold uppercase">Amount Due</Td>
                <Td className={`text-right font-mono font-bold ${Number(invoice.amount_due) > 0 ? "text-amber" : "text-green"}`}>
                  {fmt(invoice.amount_due, invoice.currency)}
                </Td>
              </tr>
            </tfoot>
          </Table>

          {invoice.customer_notes && (
            <div className="mt-4 pt-4 border-t border-line">
              <div className="text-xs text-muted font-bold uppercase mb-1">Notes to Customer</div>
              <p className="text-sm leading-normal">{invoice.customer_notes}</p>
            </div>
          )}
        </Panel>

        {/* Sidebar */}
        <Panel>
          <h2>Invoice Info</h2>
          <dl className="grid gap-2 text-sm">
            <div className="grid grid-cols-2 gap-1 items-start">
              <dt className="text-muted">Status</dt>
              <dd><StatusBadge status={invoice.status} /></dd>
            </div>
            <div className="grid grid-cols-2 gap-1 items-start">
              <dt className="text-muted">Customer</dt>
              <dd>{invoice.customer_name ?? "—"}</dd>
            </div>
            {invoice.customer_email && (
              <div className="grid grid-cols-2 gap-1 items-start">
                <dt className="text-muted">Email</dt>
                <dd className="truncate text-xs">{invoice.customer_email}</dd>
              </div>
            )}
            <div className="grid grid-cols-2 gap-1 items-start">
              <dt className="text-muted">Issue Date</dt>
              <dd>{fmtDate(invoice.issue_date)}</dd>
            </div>
            <div className="grid grid-cols-2 gap-1 items-start">
              <dt className="text-muted">Due Date</dt>
              <dd>{fmtDate(invoice.due_date)}</dd>
            </div>
            {invoice.sent_at && (
              <div className="grid grid-cols-2 gap-1 items-start">
                <dt className="text-muted">Sent</dt>
                <dd>{fmtDate(invoice.sent_at)}</dd>
              </div>
            )}
            {invoice.paid_at && (
              <div className="grid grid-cols-2 gap-1 items-start">
                <dt className="text-muted">Paid</dt>
                <dd className="text-green">{fmtDate(invoice.paid_at)}</dd>
              </div>
            )}
            <div className="pt-2 border-t border-line">
              <div className="flex justify-between">
                <span className="text-muted">Total</span>
                <span className="font-mono">{fmt(invoice.total, invoice.currency)}</span>
              </div>
              <div className="flex justify-between mt-1">
                <span className="text-muted">Paid</span>
                <span className="font-mono text-green">{fmt(invoice.amount_paid, invoice.currency)}</span>
              </div>
              <div className="flex justify-between mt-1 font-bold">
                <span>Amount Due</span>
                <span className={`font-mono ${Number(invoice.amount_due) > 0 ? "text-amber" : "text-green"}`}>
                  {fmt(invoice.amount_due, invoice.currency)}
                </span>
              </div>
            </div>
          </dl>
        </Panel>
      </div>

      {/* Modals */}
      {modal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm" onClick={() => !actionBusy && setModal(null)}>
          <div className="w-full max-w-md m-4 p-6 rounded-xl border border-line bg-panel shadow-xl" onClick={e => e.stopPropagation()}>
            {modal === "post" && (
              <>
                <h2 className="mb-2">Finalize Invoice</h2>
                <p className="text-muted text-sm mb-4">
                  This will post the invoice and create a journal entry (Accounts Receivable debit, Revenue credit). The invoice cannot be edited after posting.
                </p>
                {actionError && <p className="text-red text-sm mb-3">{actionError}</p>}
                <div className="flex gap-2 justify-end">
                  <Button variant="ghost" onClick={() => setModal(null)} disabled={actionBusy}>Cancel</Button>
                  <Button variant="primary" onClick={() => doAction("post", {})} disabled={actionBusy}>
                    {actionBusy ? "Posting…" : "Post Invoice"}
                  </Button>
                </div>
              </>
            )}
            {modal === "payment" && (
              <>
                <h2 className="mb-2">Record Payment</h2>
                <p className="text-muted text-sm mb-4">Records payment and creates a journal entry (Cash debit, AR credit).</p>
                <div className="grid gap-3 mb-4">
                  <div className="grid gap-1.5">
                    <label className="text-xs text-muted font-bold uppercase">Amount</label>
                    <Input type="number" value={payAmount} onChange={e => setPayAmount(e.target.value)} min="0.01" step="0.01"/>
                  </div>
                  <div className="grid gap-1.5">
                    <label className="text-xs text-muted font-bold uppercase">Payment Date</label>
                    <Input type="date" value={payDate} onChange={e => setPayDate(e.target.value)}/>
                  </div>
                  <div className="grid gap-1.5">
                    <label className="text-xs text-muted font-bold uppercase">Payment Method</label>
                    <Select value={payMethod} onChange={e => setPayMethod(e.target.value)}>
                      <option value="bank_transfer">Bank Transfer</option>
                      <option value="cash">Cash</option>
                      <option value="check">Check</option>
                      <option value="credit_card">Credit Card</option>
                      <option value="other">Other</option>
                    </Select>
                  </div>
                  <div className="grid gap-1.5">
                    <label className="text-xs text-muted font-bold uppercase">Reference (optional)</label>
                    <Input type="text" value={payRef} onChange={e => setPayRef(e.target.value)} placeholder="e.g. bank transaction ID"/>
                  </div>
                </div>
                {actionError && <p className="text-red text-sm mb-3">{actionError}</p>}
                <div className="flex gap-2 justify-end">
                  <Button variant="ghost" onClick={() => setModal(null)} disabled={actionBusy}>Cancel</Button>
                  <Button variant="primary" onClick={() => doAction("record-payment", {
                    amount: payAmount,
                    payment_date: payDate,
                    payment_method: payMethod,
                    reference: payRef || undefined,
                  })} disabled={actionBusy}>
                    {actionBusy ? "Recording…" : "Record Payment"}
                  </Button>
                </div>
              </>
            )}
            {modal === "void" && (
              <>
                <h2 className="mb-2">Void Invoice</h2>
                <p className="text-muted text-sm mb-4">This will cancel the invoice. This action cannot be undone.</p>
                {actionError && <p className="text-red text-sm mb-3">{actionError}</p>}
                <div className="flex gap-2 justify-end">
                  <Button variant="ghost" onClick={() => setModal(null)} disabled={actionBusy}>Back</Button>
                  <Button variant="danger" onClick={() => doAction("void", {})} disabled={actionBusy}>
                    {actionBusy ? "Voiding…" : "Void Invoice"}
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
