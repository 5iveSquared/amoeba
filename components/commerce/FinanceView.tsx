"use client";

import { useCallback, useEffect, useState } from "react";
import { RefreshCw, TrendingDown, TrendingUp, X } from "lucide-react";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import type { GmailConnection, LedgerAccount, PnLReport, TrialBalanceReport } from "./types";
import { GmailInbox } from "./GmailInbox";
import { GmailSettings } from "./GmailSettings";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";
import { Table, Td, Th } from "@/components/ui/Table";
import { Input } from "@/components/ui/Form";

type Tab = "pnl" | "trial-balance" | "accounts" | "inbox" | "gmail";

function fmt(value: string | number, currency = "USD") {
  return new Intl.NumberFormat("en-US", { style: "currency", currency }).format(Number(value));
}

function fmtNum(value: string | number) {
  return new Intl.NumberFormat("en-US", { minimumFractionDigits: 2 }).format(Number(value));
}

export function FinanceView({
  businessId,
  businessLabel,
  client,
}: {
  businessId: string;
  businessLabel: string;
  client: AmoebaApiClient;
}) {
  const [tab, setTab] = useState<Tab>("pnl");
  const [gmailToast, setGmailToast] = useState<"connected" | "error" | null>(null);
  const today = new Date().toISOString().split("T")[0];
  const yearStart = `${new Date().getFullYear()}-01-01`;

  const [pnlFrom, setPnlFrom] = useState(yearStart);
  const [pnlTo, setPnlTo] = useState(today);
  const [pnl, setPnl] = useState<PnLReport | null>(null);
  const [pnlLoading, setPnlLoading] = useState(false);
  const [pnlError, setPnlError] = useState<string | null>(null);

  const [tbAsOf, setTbAsOf] = useState(today);
  const [tb, setTb] = useState<TrialBalanceReport | null>(null);
  const [tbLoading, setTbLoading] = useState(false);
  const [tbError, setTbError] = useState<string | null>(null);

  const [accounts, setAccounts] = useState<LedgerAccount[] | null>(null);
  const [accLoading, setAccLoading] = useState(false);
  const [accError, setAccError] = useState<string | null>(null);
  const [accSearch, setAccSearch] = useState("");

  const currency = "USD";

  // One fetch, shared by both Gmail tabs, so they can never disagree about
  // whether the connection is alive.
  const [connection, setConnection] = useState<GmailConnection | null>(null);
  // `connection === null` cannot distinguish "not fetched yet" from "not
  // connected", so the children need this to avoid flashing "Connect Gmail"
  // at someone who is already connected.
  const [connectionLoading, setConnectionLoading] = useState(true);
  // The third state, and the reason it exists: a failed request is not "no
  // connection". Reporting it as one is the same conflation this feature
  // removed from the database — a 500, an expired session, or being offline
  // would show "Connect Gmail" to a business that *is* connected, and the user
  // may click it and start an OAuth round trip that fixes nothing. The status
  // endpoint was built never to fail with the state, so if it fails at all we
  // know nothing about the connection, and say so.
  const [connectionError, setConnectionError] = useState(false);

  const loadConnection = useCallback(async () => {
    if (businessId === "all") return;
    setConnectionLoading(true);
    try {
      const r = await client.get<GmailConnection | null>(`/v1/businesses/${businessId}/connectors/gmail`);
      // A disconnected business returns `{}` — no `data` key at all.
      setConnection(r.data ?? null);
      setConnectionError(false);
    } catch {
      // `connection` is deliberately left as it was. Overwriting a known-good
      // value with null would assert the very thing we just failed to check.
      setConnectionError(true);
    } finally {
      setConnectionLoading(false);
    }
  }, [businessId, client]);

  function loadPnl() {
    if (businessId === "all") return;
    setPnlLoading(true);
    setPnlError(null);
    client
      .get<PnLReport>(`/v1/businesses/${businessId}/accounting/profit-loss?date_from=${pnlFrom}&date_to=${pnlTo}&currency=${currency}`)
      .then(r => setPnl(r.data))
      .catch(() => setPnlError("Could not load P&L report."))
      .finally(() => setPnlLoading(false));
  }

  function loadTb() {
    if (businessId === "all") return;
    setTbLoading(true);
    setTbError(null);
    client
      .get<TrialBalanceReport>(`/v1/businesses/${businessId}/accounting/trial-balance?as_of=${tbAsOf}&currency=${currency}`)
      .then(r => setTb(r.data))
      .catch(() => setTbError("Could not load trial balance."))
      .finally(() => setTbLoading(false));
  }

  function loadAccounts() {
    if (businessId === "all") return;
    setAccLoading(true);
    setAccError(null);
    client
      .get<LedgerAccount[]>(`/v1/businesses/${businessId}/accounting/chart-of-accounts`)
      .then(r => setAccounts(r.data))
      .catch(() => setAccError("Could not load chart of accounts."))
      .finally(() => setAccLoading(false));
  }

  useEffect(() => { if (tab === "pnl") loadPnl(); }, [businessId, tab]);
  useEffect(() => { if (tab === "trial-balance") loadTb(); }, [businessId, tab]);
  useEffect(() => { if (tab === "accounts") loadAccounts(); }, [businessId, tab]);
  useEffect(() => {
    if (tab === "inbox" || tab === "gmail") void loadConnection();
  }, [tab, loadConnection]);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const gmailParam = params.get("gmail");
    if (gmailParam === "connected" || gmailParam === "error") {
      setGmailToast(gmailParam);
      if (gmailParam === "connected") setTab("gmail");
      params.delete("gmail");
      const newSearch = params.toString();
      window.history.replaceState(null, "", newSearch ? `?${newSearch}` : window.location.pathname);
    }
  }, []);

  if (businessId === "all") {
    return (
      <>
        {gmailToast && (
          <div className={`flex items-center justify-between gap-3 px-4 py-3 rounded-lg mb-4 text-sm font-medium ${gmailToast === "connected" ? "bg-green/10 text-green border border-green/20" : "bg-red/10 text-red border border-red/20"}`}>
            <span>{gmailToast === "connected" ? "Gmail connected successfully." : "Gmail connection failed. Please try again."}</span>
            <button type="button" onClick={() => setGmailToast(null)} aria-label="Dismiss Gmail connection message" className="shrink-0 opacity-70 hover:opacity-100 transition-opacity"><X size={14} /></button>
          </div>
        )}
        <Panel as="div">
          <p className="text-muted">Select a specific business to view financial reports.</p>
        </Panel>
      </>
    );
  }

  const filteredAccounts = accounts?.filter(a =>
    !accSearch || a.name.toLowerCase().includes(accSearch.toLowerCase()) || a.account_code.toLowerCase().includes(accSearch.toLowerCase())
  );

  return (
    <>
      <div className="flex items-start justify-between gap-4 mb-[18px]">
        <div>
          <div className="text-teal text-xs font-bold uppercase">{businessLabel}</div>
          <h1>Finance</h1>
          <p className="text-muted leading-normal">Financial reports and chart of accounts.</p>
        </div>
      </div>

      {/* Gmail connection banner */}
      {gmailToast && (
        <div className={`flex items-center justify-between gap-3 px-4 py-3 rounded-lg mb-4 text-sm font-medium ${gmailToast === "connected" ? "bg-green/10 text-green border border-green/20" : "bg-red/10 text-red border border-red/20"}`}>
          <span>{gmailToast === "connected" ? "Gmail connected successfully." : "Gmail connection failed. Please try again."}</span>
          <button type="button" onClick={() => setGmailToast(null)} aria-label="Dismiss Gmail connection message" className="shrink-0 opacity-70 hover:opacity-100 transition-opacity">
            <X size={14} />
          </button>
        </div>
      )}

      {/* Tab bar */}
      <div className="flex gap-1 mb-4 border-b border-line pb-0">
        {([["pnl", "Profit & Loss"], ["trial-balance", "Trial Balance"], ["accounts", "Chart of Accounts"], ["inbox", "Inbox"], ["gmail", "Gmail"]] as [Tab, string][]).map(([t, label]) => (
          <button
            key={t}
            onClick={() => setTab(t)}
            className={`px-4 py-2.5 text-sm font-bold border-b-2 transition-colors -mb-px ${tab === t ? "border-teal text-teal" : "border-transparent text-muted hover:text-text"}`}
          >
            {label}
          </button>
        ))}
      </div>

      {/* P&L */}
      {tab === "pnl" && (
        <div className="grid gap-4">
          <Panel as="div" className="flex flex-wrap items-end gap-3">
            <div className="grid gap-1.5">
              <label className="text-xs text-muted font-bold uppercase">From</label>
              <Input type="date" value={pnlFrom} onChange={e => setPnlFrom(e.target.value)}/>
            </div>
            <div className="grid gap-1.5">
              <label className="text-xs text-muted font-bold uppercase">To</label>
              <Input type="date" value={pnlTo} onChange={e => setPnlTo(e.target.value)}/>
            </div>
            <Button variant="primary" onClick={loadPnl} disabled={pnlLoading}>
              <RefreshCw size={14} className={pnlLoading ? "animate-spin" : ""} />
              {pnlLoading ? "Loading…" : "Run Report"}
            </Button>
          </Panel>

          {pnlError && <Panel as="div" className="text-red">{pnlError}</Panel>}

          {pnl && (
            <>
              {/* Summary cards */}
              <div className="grid grid-cols-3 gap-4 items-start">
                <Panel as="div" border="border-teal/30">
                  <div className="flex items-center gap-2 text-muted text-xs uppercase mb-2"><TrendingUp size={14} />Total Income</div>
                  <div className="text-2xl font-[760] text-green">{fmt(pnl.income.total, currency)}</div>
                </Panel>
                <Panel as="div" border="border-red/20">
                  <div className="flex items-center gap-2 text-muted text-xs uppercase mb-2"><TrendingDown size={14} />Total Expenses</div>
                  <div className="text-2xl font-[760] text-red">{fmt(pnl.expenses.total, currency)}</div>
                </Panel>
                <Panel as="div" border={Number(pnl.net_profit) >= 0 ? "border-green/30" : "border-red/30"}>
                  <div className="text-muted text-xs uppercase mb-2">Net Profit</div>
                  <div className={`text-2xl font-[760] ${Number(pnl.net_profit) >= 0 ? "text-green" : "text-red"}`}>
                    {fmt(pnl.net_profit, currency)}
                  </div>
                </Panel>
              </div>

              <div className="grid grid-cols-2 gap-4 items-start">
                {/* Income */}
                <Panel>
                  <h2 className="flex items-center gap-2"><TrendingUp size={16} className="text-green" />Income</h2>
                  {pnl.income.lines.length === 0 ? (
                    <p className="text-muted text-sm">No income transactions in this period.</p>
                  ) : (
                    <Table>
                      <thead><tr><Th>Account</Th><Th>Name</Th><Th className="text-right">Amount</Th></tr></thead>
                      <tbody>
                        {pnl.income.lines.map(l => (
                          <tr key={l.account_code}>
                            <Td className="font-mono text-xs text-muted">{l.account_code}</Td>
                            <Td>{l.account_name}</Td>
                            <Td className="text-right font-mono text-green">{fmt(l.amount, currency)}</Td>
                          </tr>
                        ))}
                      </tbody>
                      <tfoot>
                        <tr className="border-t border-teal/20">
                          <Td colSpan={2} className="text-right font-bold text-xs uppercase">Total Income</Td>
                          <Td className="text-right font-mono font-bold text-green">{fmt(pnl.income.total, currency)}</Td>
                        </tr>
                      </tfoot>
                    </Table>
                  )}
                </Panel>

                {/* Expenses */}
                <Panel>
                  <h2 className="flex items-center gap-2"><TrendingDown size={16} className="text-red" />Expenses</h2>
                  {pnl.expenses.lines.length === 0 ? (
                    <p className="text-muted text-sm">No expense transactions in this period.</p>
                  ) : (
                    <Table>
                      <thead><tr><Th>Account</Th><Th>Name</Th><Th className="text-right">Amount</Th></tr></thead>
                      <tbody>
                        {pnl.expenses.lines.map(l => (
                          <tr key={l.account_code}>
                            <Td className="font-mono text-xs text-muted">{l.account_code}</Td>
                            <Td>{l.account_name}</Td>
                            <Td className="text-right font-mono text-red">{fmt(l.amount, currency)}</Td>
                          </tr>
                        ))}
                      </tbody>
                      <tfoot>
                        <tr className="border-t border-teal/20">
                          <Td colSpan={2} className="text-right font-bold text-xs uppercase">Total Expenses</Td>
                          <Td className="text-right font-mono font-bold text-red">{fmt(pnl.expenses.total, currency)}</Td>
                        </tr>
                      </tfoot>
                    </Table>
                  )}
                </Panel>
              </div>
            </>
          )}
        </div>
      )}

      {/* Trial Balance */}
      {tab === "trial-balance" && (
        <div className="grid gap-4">
          <Panel as="div" className="flex flex-wrap items-end gap-3">
            <div className="grid gap-1.5">
              <label className="text-xs text-muted font-bold uppercase">As of</label>
              <Input type="date" value={tbAsOf} onChange={e => setTbAsOf(e.target.value)}/>
            </div>
            <Button variant="primary" onClick={loadTb} disabled={tbLoading}>
              <RefreshCw size={14} className={tbLoading ? "animate-spin" : ""} />
              {tbLoading ? "Loading…" : "Run Report"}
            </Button>
          </Panel>

          {tbError && <Panel as="div" className="text-red">{tbError}</Panel>}

          {tb && (
            <Panel>
              <h2>Trial Balance — as of {tb.as_of}</h2>
              {tb.lines.length === 0 ? (
                <p className="text-muted">No posted journal entries found for this date.</p>
              ) : (
                <div className="overflow-x-auto">
                  <Table>
                    <thead>
                      <tr>
                        <Th>Code</Th>
                        <Th>Account</Th>
                        <Th>Type</Th>
                        <Th className="text-right">Debit</Th>
                        <Th className="text-right">Credit</Th>
                        <Th className="text-right">Balance</Th>
                      </tr>
                    </thead>
                    <tbody>
                      {tb.lines.map(l => (
                        <tr key={l.account_code}>
                          <Td className="font-mono text-xs text-muted">{l.account_code}</Td>
                          <Td>{l.account_name}</Td>
                          <Td className="text-xs text-muted">{l.account_type}</Td>
                          <Td className="text-right font-mono">{Number(l.debit_total) > 0 ? fmtNum(l.debit_total) : "—"}</Td>
                          <Td className="text-right font-mono">{Number(l.credit_total) > 0 ? fmtNum(l.credit_total) : "—"}</Td>
                          <Td className={`text-right font-mono font-bold ${Number(l.balance) >= 0 ? "" : "text-red"}`}>
                            {fmtNum(l.balance)}
                          </Td>
                        </tr>
                      ))}
                    </tbody>
                    <tfoot>
                      <tr className="border-t border-teal/20 font-bold">
                        <Td colSpan={3} className="text-right text-xs uppercase">Totals</Td>
                        <Td className="text-right font-mono">{fmtNum(tb.total_debits)}</Td>
                        <Td className="text-right font-mono">{fmtNum(tb.total_credits)}</Td>
                        <Td className={`text-right font-mono ${Number(tb.total_debits) === Number(tb.total_credits) ? "text-green" : "text-red"}`}>
                          {Number(tb.total_debits) === Number(tb.total_credits) ? "Balanced ✓" : "Out of balance!"}
                        </Td>
                      </tr>
                    </tfoot>
                  </Table>
                </div>
              )}
            </Panel>
          )}
        </div>
      )}

      {/* Gmail Inbox */}
      {tab === "inbox" && businessId !== "all" && (
        <GmailInbox
          businessId={businessId}
          client={client}
          connection={connection}
          connectionError={connectionError}
          onConnectionChanged={loadConnection}
        />
      )}
      {tab === "inbox" && businessId === "all" && (
        <p className="text-sm text-muted py-8 text-center">Select a specific business to view its Gmail inbox.</p>
      )}

      {/* Gmail Settings */}
      {tab === "gmail" && businessId !== "all" && (
        <GmailSettings
          businessId={businessId}
          client={client}
          connection={connection}
          connectionLoading={connectionLoading}
          connectionError={connectionError}
          onConnectionChanged={loadConnection}
        />
      )}
      {tab === "gmail" && businessId === "all" && (
        <p className="text-sm text-muted py-8 text-center">Select a specific business to manage Gmail settings.</p>
      )}

      {/* Chart of Accounts */}
      {tab === "accounts" && (
        <div className="grid gap-4">
          <Panel as="div">
            <Input
              type="text"
              className="w-full max-w-sm"
              placeholder="Search accounts…"
              value={accSearch}
              onChange={e => setAccSearch(e.target.value)}
            />
          </Panel>

          {accError && <Panel as="div" className="text-red">{accError}</Panel>}

          {accLoading && <Panel as="div">Loading accounts…</Panel>}

          {filteredAccounts && (
            <Panel>
              <h2>Chart of Accounts ({filteredAccounts.length})</h2>
              <div className="overflow-x-auto">
                <Table>
                  <thead>
                    <tr>
                      <Th>Code</Th>
                      <Th>Name</Th>
                      <Th>Type</Th>
                      <Th>Normal Balance</Th>
                      <Th>Active</Th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredAccounts.map(a => (
                      <tr key={a.id}>
                        <Td className="font-mono text-xs">{a.account_code}</Td>
                        <Td>{a.name}</Td>
                        <Td className="text-xs text-muted">{a.account_type}</Td>
                        <Td className="text-xs text-muted">{a.normal_balance}</Td>
                        <Td>
                          <span className={`text-xs ${a.active ? "text-green" : "text-muted"}`}>
                            {a.active ? "Active" : "Inactive"}
                          </span>
                        </Td>
                      </tr>
                    ))}
                  </tbody>
                </Table>
              </div>
            </Panel>
          )}
        </div>
      )}
    </>
  );
}
