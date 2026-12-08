"use client";

import { useEffect, useState } from "react";
import { FileText, Plus, RefreshCw } from "lucide-react";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import type { VendorBillSummary } from "./types";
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
  void: "text-muted",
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

type TabKey = "all" | "draft" | "posted" | "paid";

const TABS: { key: TabKey; label: string }[] = [
  { key: "all", label: "All" },
  { key: "draft", label: "Draft" },
  { key: "posted", label: "Posted" },
  { key: "paid", label: "Paid" },
];

const TODAY = new Date().toISOString().split("T")[0];

function isOverdue(bill: VendorBillSummary): boolean {
  return (
    bill.status.toLowerCase() === "posted" &&
    bill.due_date != null &&
    bill.due_date < TODAY
  );
}

export function BillList({
  businessId,
  businessLabel = "",
  client,
  navigate,
}: {
  businessId: string;
  businessLabel?: string;
  client: AmoebaApiClient;
  navigate: (path: string, businessId: string) => void;
}) {
  const [activeTab, setActiveTab] = useState<TabKey>("all");
  const [bills, setBills] = useState<VendorBillSummary[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  async function load(tab: TabKey) {
    setLoading(true);
    setError(null);
    try {
      const statusParam = tab === "all" ? "" : `&status=${tab}`;
      const r = await client.get<VendorBillSummary[]>(
        `/v1/businesses/${businessId}/vendor-bills?limit=50${statusParam}`
      );
      setBills(r.data);
    } catch {
      setError("Failed to load vendor bills.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { void load(activeTab); }, [businessId, activeTab]);

  function handleTabChange(tab: TabKey) {
    setActiveTab(tab);
    setBills(null);
  }

  return (
    <>
      <div className="flex items-start justify-between gap-4 mb-[18px]">
        <div>
          <div className="text-teal text-xs font-bold uppercase">{businessLabel}</div>
          <h1>Vendor Bills</h1>
          <p className="text-muted leading-normal">Track expenses and amounts owed to vendors.</p>
        </div>
        <div className="mt-3.5">
          <Button variant="primary" onClick={() => navigate("/bills/new", businessId)}>
            <Plus size={14} /> New Bill
          </Button>
        </div>
      </div>

      {/* Tab bar */}
      <div className="flex gap-1 mb-4 border-b border-line">
        {TABS.map(({ key, label }) => (
          <button
            key={key}
            onClick={() => handleTabChange(key)}
            className={`px-4 py-2 text-sm font-medium transition-colors border-b-2 -mb-px ${
              activeTab === key
                ? "border-teal text-teal"
                : "border-transparent text-muted hover:text-text"
            }`}
          >
            {label}
          </button>
        ))}
      </div>

      {loading && <Panel as="div" aria-live="polite">Loading bills…</Panel>}

      {error && (
        <Panel as="div">
          <p className="text-red mb-3">{error}</p>
          <Button variant="ghost" onClick={() => load(activeTab)}>
            <RefreshCw size={14} /> Retry
          </Button>
        </Panel>
      )}

      {!loading && !error && bills !== null && (
        <Panel>
          {bills.length === 0 ? (
            <div className="flex flex-col items-center gap-3 py-12 text-muted">
              <FileText size={32} />
              <p>No vendor bills{activeTab !== "all" ? ` with status "${activeTab}"` : ""} yet.</p>
            </div>
          ) : (
            <Table>
              <thead>
                <tr>
                  <Th>Bill #</Th>
                  <Th>Vendor</Th>
                  <Th>Bill Date</Th>
                  <Th>Due Date</Th>
                  <Th className="text-right">Total</Th>
                  <Th className="text-right">Amount Due</Th>
                  <Th>Status</Th>
                </tr>
              </thead>
              <tbody>
                {bills.map((bill) => (
                  <tr
                    key={bill.id}
                    className="cursor-pointer hover:bg-white/[0.03]"
                    onClick={() => navigate(`/bills/${bill.id}`, businessId)}
                  >
                    <Td className="font-mono text-sm">{bill.bill_number}</Td>
                    <Td>{bill.vendor_name ?? <span className="text-muted">—</span>}</Td>
                    <Td>{fmtDate(bill.bill_date)}</Td>
                    <Td className={isOverdue(bill) ? "text-red font-medium" : ""}>
                      {fmtDate(bill.due_date)}
                    </Td>
                    <Td className="text-right font-mono">{fmt(bill.total, bill.currency)}</Td>
                    <Td className={`text-right font-mono ${Number(bill.amount_due) > 0 ? "text-amber" : "text-green"}`}>
                      {fmt(bill.amount_due, bill.currency)}
                    </Td>
                    <Td><StatusDot status={bill.status} /></Td>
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
