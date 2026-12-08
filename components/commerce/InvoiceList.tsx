"use client";

import { FileText, Plus, RefreshCw } from "lucide-react";
import type { InvoiceSummary } from "./types";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";
import { Table, Td, Th } from "@/components/ui/Table";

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

function StatusDot({ status }: { status: string }) {
  const cls = STATUS_CLASS[status.toLowerCase()] ?? "text-muted";
  return (
    <span className={`inline-flex items-center gap-1.5 text-xs ${cls}`}>
      <span className="w-[7px] h-[7px] rounded-full bg-current shadow-[0_0_8px_currentColor]" />
      {status}
    </span>
  );
}

export function InvoiceList({
  businessId,
  businessLabel,
  invoices,
  loading,
  error,
  onRetry,
  navigate,
}: {
  businessId: string;
  businessLabel: string;
  invoices: InvoiceSummary[] | null;
  loading: boolean;
  error: string | null;
  onRetry: () => void;
  navigate: (path: string, businessId: string) => void;
}) {
  return (
    <>
      <div className="flex items-start justify-between gap-4 mb-[18px]">
        <div>
          <div className="text-teal text-xs font-bold uppercase">{businessLabel}</div>
          <h1>Invoices</h1>
          <p className="text-muted leading-normal">
            Create an invoice directly, or generate one from a confirmed sale order.
          </p>
        </div>
        {businessId !== "all" && (
          <div className="flex gap-2 mt-3.5">
            <Button variant="primary" onClick={() => navigate("/invoices/new", businessId)}>
              <Plus size={15} /> New Invoice
            </Button>
          </div>
        )}
      </div>

      {loading && <Panel as="div" aria-live="polite">Loading invoices…</Panel>}

      {error && (
        <Panel as="div">
          <p className="text-red mb-3">{error}</p>
          <Button variant="ghost" onClick={onRetry}><RefreshCw size={14} /> Retry</Button>
        </Panel>
      )}

      {!loading && !error && invoices !== null && (
        <Panel>
          {invoices.length === 0 ? (
            <div className="flex flex-col items-center gap-3 py-12 text-muted">
              <FileText size={32} />
              <p className="m-0 text-center">
                No invoices yet. Create one here, or confirm a sale order and generate
                an invoice from its detail page.
              </p>
              {businessId !== "all" && (
                <div className="flex gap-2">
                  <Button variant="primary" onClick={() => navigate("/invoices/new", businessId)}>
                    <Plus size={15} /> New Invoice
                  </Button>
                  <Button variant="ghost" onClick={() => navigate("/orders", businessId)}>
                    Go to orders
                  </Button>
                </div>
              )}
            </div>
          ) : (
            <Table>
              <thead>
                <tr>
                  <Th>Invoice #</Th>
                  <Th>Order</Th>
                  <Th>Customer</Th>
                  <Th>Issue Date</Th>
                  <Th>Due Date</Th>
                  <Th>Status</Th>
                  <Th className="text-right">Total</Th>
                  <Th className="text-right">Amount Due</Th>
                </tr>
              </thead>
              <tbody>
                {invoices.map((inv) => (
                  <tr
                    key={inv.id}
                    className="cursor-pointer hover:bg-white/[0.03]"
                    onClick={() => navigate(`/invoices/${inv.id}`, businessId)}
                  >
                    <Td className="font-mono text-sm">{inv.invoice_number}</Td>
                    <Td className="font-mono text-sm text-muted">{inv.order_number ?? "—"}</Td>
                    <Td>{inv.customer_name ?? <span className="text-muted">—</span>}</Td>
                    <Td>{fmtDate(inv.issue_date)}</Td>
                    <Td>{fmtDate(inv.due_date)}</Td>
                    <Td><StatusDot status={inv.status} /></Td>
                    <Td className="text-right font-mono">{fmt(inv.total, inv.currency)}</Td>
                    <Td className={`text-right font-mono ${Number(inv.amount_due) > 0 ? "text-amber" : "text-green"}`}>
                      {fmt(inv.amount_due, inv.currency)}
                    </Td>
                  </tr>
                ))}
              </tbody>
            </Table>
          )}
        </Panel>
      )}
    </>
  );
}
