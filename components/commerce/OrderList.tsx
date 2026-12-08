"use client";

import { useEffect, useState } from "react";
import { AlertTriangle, Plus, RefreshCw, ShoppingCart } from "lucide-react";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import type { OrderSummary } from "./types";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";
import { Table, Td, Th } from "@/components/ui/Table";

type Tab = "all" | "quotes" | "sales" | "cancelled";

function fmt(value: string, currency: string) {
  return new Intl.NumberFormat("en-US", { style: "currency", currency }).format(Number(value));
}

function fmtDate(value?: string | null) {
  if (!value) return "—";
  return new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric" }).format(new Date(value));
}

function isExpired(order: OrderSummary): boolean {
  if (!order.quote_valid_until) return false;
  if (!["quote", "sent"].includes(order.status)) return false;
  return new Date(order.quote_valid_until) < new Date(new Date().toDateString());
}

const STATUS_COLOR: Record<string, string> = {
  draft: "text-amber",
  quote: "text-violet",
  sent: "text-teal",
  sale: "text-green",
  cancel: "text-red",
  cancelled: "text-red",
};

function StatusBadge({ order }: { order: OrderSummary }) {
  const expired = isExpired(order);
  if (expired) {
    return (
      <span className="inline-flex items-center gap-1 text-xs text-red font-medium">
        <AlertTriangle size={11} />
        expired
      </span>
    );
  }
  const cls = STATUS_COLOR[order.status.toLowerCase()] ?? "text-muted";
  return (
    <span className={`inline-flex items-center gap-1.5 text-xs ${cls}`}>
      <span className="w-[7px] h-[7px] rounded-full bg-current shadow-[0_0_8px_currentColor]" />
      {order.status}
    </span>
  );
}

function filterOrders(orders: OrderSummary[], tab: Tab): OrderSummary[] {
  switch (tab) {
    case "quotes":
      return orders.filter(o => ["draft", "quote", "sent"].includes(o.status));
    case "sales":
      return orders.filter(o => o.status === "sale");
    case "cancelled":
      return orders.filter(o => ["cancel", "cancelled"].includes(o.status));
    default:
      return orders;
  }
}

function sortOrders(orders: OrderSummary[], tab: Tab): OrderSummary[] {
  if (tab !== "quotes") return orders;
  // Expired quotes float to the top so they get attention
  return [...orders].sort((a, b) => {
    const aExp = isExpired(a) ? 0 : 1;
    const bExp = isExpired(b) ? 0 : 1;
    return aExp - bExp;
  });
}

export function OrderList({
  businessId,
  businessLabel,
  client,
  navigate,
}: {
  businessId: string;
  businessLabel: string;
  client: AmoebaApiClient;
  navigate: (path: string, businessId: string) => void;
}) {
  const [orders, setOrders] = useState<OrderSummary[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [tab, setTab] = useState<Tab>("all");

  useEffect(() => {
    if (businessId === "all") { setOrders(null); return; }
    let live = true;
    setLoading(true);
    setError(null);
    client
      .get<OrderSummary[]>(`/v1/workspace/orders?business_id=${encodeURIComponent(businessId)}&limit=100`)
      .then((r) => { if (live) setOrders(r.data); })
      .catch(() => { if (live) setError("Could not load orders."); })
      .finally(() => { if (live) setLoading(false); });
    return () => { live = false; };
  }, [businessId, client, attempt]);

  if (businessId === "all") {
    return <Panel as="div"><p className="text-muted">Select a specific business to manage orders.</p></Panel>;
  }

  const quoteCount  = orders ? orders.filter(o => ["draft", "quote", "sent"].includes(o.status)).length : 0;
  const saleCount   = orders ? orders.filter(o => o.status === "sale").length : 0;
  const cancelCount = orders ? orders.filter(o => ["cancel", "cancelled"].includes(o.status)).length : 0;
  const expiredCount = orders ? orders.filter(isExpired).length : 0;

  const visible = orders ? sortOrders(filterOrders(orders, tab), tab) : [];

  return (
    <>
      {/* Header */}
      <div className="flex items-start justify-between gap-4 mb-[18px]">
        <div>
          <div className="text-teal text-xs font-bold uppercase">{businessLabel}</div>
          <h1>Orders</h1>
          <p className="text-muted leading-normal">Manage quotes and sales orders for this business.</p>
        </div>
        <div className="flex gap-2 mt-3.5">
          <Button variant="primary" onClick={() => navigate("/orders/new", businessId)}>
            <Plus size={15} /> New Quote
          </Button>
        </div>
      </div>

      {/* Tab bar */}
      <div className="flex gap-0 border-b border-line mb-4">
        {(
          [
            { key: "all" as Tab, label: "All", count: orders?.length ?? null },
            { key: "quotes" as Tab, label: "Quotes", count: quoteCount || null, alert: expiredCount > 0 },
            { key: "sales" as Tab, label: "Sales", count: saleCount || null },
            { key: "cancelled" as Tab, label: "Cancelled", count: cancelCount || null },
          ] as { key: Tab; label: string; count: number | null; alert?: boolean }[]
        ).map(({ key, label, count, alert }) => (
          <button
            key={key}
            onClick={() => setTab(key)}
            className={[
              "relative px-4 py-2.5 text-sm font-medium border-b-2 transition-colors -mb-px",
              tab === key
                ? "border-teal text-teal"
                : "border-transparent text-muted hover:text-foreground",
            ].join(" ")}
          >
            {label}
            {count !== null && (
              <span className={[
                "ml-1.5 px-1.5 py-0.5 rounded-full text-xs font-bold",
                tab === key ? "bg-teal/15 text-teal" : "bg-white/[0.06] text-muted",
              ].join(" ")}>
                {count}
              </span>
            )}
            {alert && (
              <span className="ml-1 inline-flex items-center text-amber" title={`${expiredCount} expired`}>
                <AlertTriangle size={11} />
              </span>
            )}
          </button>
        ))}
      </div>

      {/* Expired callout — only on Quotes tab when there are expired ones */}
      {tab === "quotes" && expiredCount > 0 && (
        <div className="flex items-center gap-2 p-3 mb-3 rounded border border-red/25 bg-red/5 text-sm text-red">
          <AlertTriangle size={14} className="shrink-0" />
          <span>
            {expiredCount === 1
              ? "1 quote has passed its validity date and needs follow-up or cancellation."
              : `${expiredCount} quotes have passed their validity dates and need follow-up or cancellation.`}
          </span>
        </div>
      )}

      {loading && <Panel as="div" aria-live="polite">Loading orders…</Panel>}

      {error && (
        <Panel as="div">
          <p className="text-red mb-3">{error}</p>
          <Button variant="ghost" onClick={() => setAttempt(a => a + 1)}>
            <RefreshCw size={14} /> Retry
          </Button>
        </Panel>
      )}

      {!loading && !error && orders !== null && (
        <Panel>
          {visible.length === 0 ? (
            <div className="flex flex-col items-center gap-3 py-12 text-muted">
              <ShoppingCart size={32} />
              {tab === "all"
                ? <p>No orders yet. Create your first quote to get started.</p>
                : tab === "quotes"
                ? <p>No open quotes. Create a new one to start the sales process.</p>
                : tab === "sales"
                ? <p>No confirmed sales yet. Convert a quote to get started.</p>
                : <p>No cancelled orders.</p>}
              {tab !== "cancelled" && (
                <Button variant="primary" onClick={() => navigate("/orders/new", businessId)}>
                  <Plus size={15} /> New Quote
                </Button>
              )}
            </div>
          ) : (
            <Table>
              <thead>
                <tr>
                  <Th>Order #</Th>
                  <Th>Customer</Th>
                  <Th>Status</Th>
                  {tab === "quotes" && <Th>Valid Until</Th>}
                  {tab === "sales"  && <Th>Confirmed</Th>}
                  <Th>Currency</Th>
                  <Th className="text-right">Total</Th>
                </tr>
              </thead>
              <tbody>
                {visible.map((order) => {
                  const expired = isExpired(order);
                  return (
                    <tr
                      key={order.id}
                      className={[
                        "cursor-pointer hover:bg-white/[0.03]",
                        expired ? "bg-red/[0.03]" : "",
                      ].join(" ")}
                      onClick={() => navigate(`/orders/${order.id}`, businessId)}
                    >
                      <Td className="font-mono text-sm">{order.order_number}</Td>
                      <Td>{order.customer_name ?? <span className="text-muted">—</span>}</Td>
                      <Td><StatusBadge order={order} /></Td>
                      {tab === "quotes" && (
                        <Td className={expired ? "text-red text-sm" : "text-sm text-muted"}>
                          {fmtDate(order.quote_valid_until)}
                        </Td>
                      )}
                      {tab === "sales" && (
                        <Td className="text-sm text-muted">{fmtDate(order.order_date)}</Td>
                      )}
                      <Td>{order.currency}</Td>
                      <Td className="text-right">{fmt(order.total, order.currency)}</Td>
                    </tr>
                  );
                })}
              </tbody>
            </Table>
          )}
        </Panel>
      )}
    </>
  );
}
