"use client";

import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Activity, AlertTriangle, BarChart3, Bell, BookOpen, Bot, Box, Building2, CalendarRange, CircleDollarSign, ClipboardList, FileText, HelpCircle, Home, Inbox, KeyRound, Landmark, Link2, ListChecks, Network, Plug, Receipt, RefreshCw, Scale, ScrollText, Settings, ShieldCheck, ShoppingCart, UserRound, Workflow, Wrench, type LucideIcon } from "lucide-react";
import { useApiClient, type AmoebaApiClient } from "@/components/ApiClientProvider";
import { StripeConnection } from "@/components/connectors/StripeConnection";
import { SchedulerSetup } from "@/components/connectors/SchedulerSetup";
import { RolePermissions } from "@/components/admin/RolePermissions";
import { Members } from "@/components/admin/Members";
import { AgentRoster } from "@/components/agents/AgentRoster";
import { Briefing } from "@/components/home/Briefing";
import { AgentDetail } from "@/components/agents/AgentDetail";
import { AgentRunTrace } from "@/components/agents/AgentRunTrace";
import { AgentTasks } from "@/components/agents/AgentTasks";
import { AgentProviderKey } from "@/components/agents/AgentProviderKey";
import { Automations } from "@/components/automations/Automations";
import { SetupScreen } from "@/components/setup/SetupScreen";
import { WorkspaceSearch } from "@/components/WorkspaceSearch";
import {
  AgentRulesScreen,
  BankAccountsScreen,
  GeneralLedgerScreen,
  JournalScreen,
  ReconciliationStatusScreen,
  ReconciliationWorkbenchScreen,
  StatementImportScreen,
  ReviewQueueScreen,
  TaxPeriodsScreen
} from "@/components/accounting/AccountingScreens";
import { TaxPrep } from "@/components/accounting/TaxPrep";
import SidebarNav from "@/components/SidebarNav";
import type { NavPreferences } from "@/lib/nav-order";
import { useSession } from "@/components/SessionProvider";
import { PartyDetail } from "@/components/commerce/PartyDetail";
import { PartyForm } from "@/components/commerce/PartyForm";
import { PartyList } from "@/components/commerce/PartyList";
import { ProductDetail } from "@/components/commerce/ProductDetail";
import { ProductForm } from "@/components/commerce/ProductForm";
import { ProductList } from "@/components/commerce/ProductList";
import { FinanceView } from "@/components/commerce/FinanceView";
import { InvoiceDetail } from "@/components/commerce/InvoiceDetail";
import { InvoiceForm } from "@/components/commerce/InvoiceForm";
import { InvoiceList } from "@/components/commerce/InvoiceList";
import { OrderDetail } from "@/components/commerce/OrderDetail";
import { OrderForm } from "@/components/commerce/OrderForm";
import { OrderList } from "@/components/commerce/OrderList";
import type { InvoiceSummary, PartyRole } from "@/components/commerce/types";
import { BillDetail } from "@/components/commerce/BillDetail";
import { BillForm } from "@/components/commerce/BillForm";
import { BillList } from "@/components/commerce/BillList";
import { AuditLog } from "@/components/audit/AuditLog";
import { ApprovalCenter } from "@/components/approvals/ApprovalCenter";
import { ApiProblemError } from "@/lib/api";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";
import { Table, Td, Th } from "@/components/ui/Table";
import { Pill } from "@/components/ui/Pill";
import { Input } from "@/components/ui/Form";

type View =
  | "home"
  | "dashboard"
  | "businesses"
  | "websites"
  | "products"
  | "customers"
  | "vendors"
  | "orders"
  | "invoices"
  | "bills"
  | "accounting"
  | "bank-accounts"
  | "reconciliation"
  | "reconciliation/work"
  | "reconciliation/import"
  | "journal"
  | "general-ledger"
  | "review-queue"
  | "tax-periods"
  | "agent-rules"
  | "tax-prep"
  | "agents"
  | "agents/roster"
  | "agents/connections"
  | "agents/keys"
  | "agents/runs"
  | "agents/tasks"
  | "settings/permissions"
  | "settings/people"
  | "settings/setup"
  | "automations"
  | "documents"
  | "approvals"
  | "audit-logs"
  | "settings";

type MeProfile = {
  id: string;
  email?: string | null;
  display_name: string;
};

type Business = {
  id: string;
  legal_name: string;
  display_name: string;
  slug: string;
  business_type?: string | null;
  country_code: string;
  timezone: string;
  base_currency: string;
  status: string;
};

type BusinessMembership = {
  membership_id: string;
  business: Business;
};

type WorkspaceHome = {
  scope: { business_id: string; business_count: number };
  businesses: Business[];
  metrics: {
    products: number;
    orders: number;
    open_invoices: number;
    pending_approvals: number;
  };
  recent_orders: Array<{
    id: string;
    business_id: string;
    order_number: string;
    status: string;
    order_date?: string;
    currency: string;
    total: string;
  }>;
  pending_approvals: Array<{
    id: string;
    business_id: string;
    resource_type: string;
    action_key: string;
    risk_level: string;
    created_at: string;
  }>;
  recent_activity: Array<{
    id: string;
    business_id: string;
    occurred_at: string;
    actor_type: string;
    action_key: string;
    resource_type?: string;
    risk_level: string;
  }>;
  /** How this person arranged their sidebar; absent until they change it. */
  nav_preferences?: NavPreferences | null;
};

type WorkspaceError = "unauthorized" | "forbidden" | "retryable";

const nav: Array<{ view: View; label: string; group: "Core" | "Sales" | "Purchases" | "Banking" | "Books" | "Tax" | "Operating" | "Governance"; icon: LucideIcon }> = [
  { view: "home", label: "Home", group: "Core", icon: Home },
  { view: "dashboard", label: "Dashboard", group: "Core", icon: BarChart3 },
  // Websites is hidden from navigation until there is a real website builder
  // behind it. The route still resolves, so an existing link keeps working.
  { view: "products", label: "Products", group: "Sales", icon: Box },
  { view: "customers", label: "Customers", group: "Sales", icon: Network },
  { view: "vendors", label: "Vendors", group: "Purchases", icon: Network },
  { view: "orders", label: "Orders", group: "Sales", icon: ShoppingCart },
  { view: "invoices", label: "Invoices", group: "Sales", icon: FileText },
  { view: "bills", label: "Bills", group: "Purchases", icon: Receipt },
  { view: "accounting", label: "Overview", group: "Books", icon: CircleDollarSign },
  { view: "bank-accounts", label: "Bank Accounts", group: "Banking", icon: Landmark },
  { view: "reconciliation", label: "Reconciliation", group: "Banking", icon: Scale },
  { view: "journal", label: "Journal", group: "Books", icon: ScrollText },
  { view: "general-ledger", label: "General Ledger", group: "Books", icon: BookOpen },
  { view: "review-queue", label: "Review Queue", group: "Books", icon: Inbox },
  { view: "tax-periods", label: "Tax Periods", group: "Tax", icon: CalendarRange },
  { view: "tax-prep", label: "Tax Prep", group: "Tax", icon: ClipboardList },
  { view: "agent-rules", label: "Agent Rules", group: "Operating", icon: ShieldCheck },
  { view: "agents", label: "Agents", group: "Operating", icon: Bot },
  { view: "automations", label: "Automations", group: "Operating", icon: Workflow },
  { view: "documents", label: "Documents", group: "Operating", icon: FileText },
  { view: "approvals", label: "Approvals", group: "Governance", icon: ShieldCheck },
  { view: "audit-logs", label: "Audit Logs", group: "Governance", icon: Activity },
  { view: "businesses", label: "Businesses", group: "Governance", icon: Building2 },
  { view: "settings", label: "Settings", group: "Governance", icon: Settings }
];

const viewTitles: Record<View, string> = {
  home: "Command Bridge",
  dashboard: "Dashboard",
  businesses: "Business Workspaces",
  websites: "Website System",
  products: "Products and Services",
  customers: "Customer CRM",
  vendors: "Vendors",
  orders: "Orders",
  invoices: "Invoices",
  bills: "Vendor Bills",
  accounting: "Accounting",
  "bank-accounts": "Bank Accounts",
  reconciliation: "Reconciliation",
  "reconciliation/work": "Reconcile",
  "reconciliation/import": "Import a statement",
  journal: "Journal",
  "general-ledger": "General Ledger",
  "review-queue": "Review Queue",
  "tax-periods": "Tax Periods",
  "agent-rules": "Agent Rules",
  "tax-prep": "Tax Prep",
  agents: "AI Agents",
  "agents/roster": "Agent Roster",
  "agents/connections": "Connections",
  "agents/keys": "API Keys",
  "agents/runs": "Agent Run",
  "agents/tasks": "Agent Tasks",
  "settings/permissions": "Permissions",
  "settings/people": "People",
  "settings/setup": "Setup",
  automations: "Automations",
  documents: "Documents",
  approvals: "Approval Center",
  "audit-logs": "Audit Logs",
  settings: "Settings"
};


function PickOneBusiness({ label }: { label: string }) {
  return (
    <Panel className="grid min-h-[200px] place-items-center text-center text-muted">
      <p className="max-w-sm">
        The {label} belongs to a single business ledger. Choose one business in
        the switcher above to work on it.
      </p>
    </Panel>
  );
}

function isView(value: string): value is View {
  return Object.prototype.hasOwnProperty.call(viewTitles, value);
}

function routeFor(view: View) {
  return view === "home" ? "/" : `/${view}`;
}

function statusTone(value: string) {
  const lower = value.toLowerCase();
  if (lower.includes("active") || lower.includes("complete") || lower.includes("low")) return "green";
  if (lower.includes("pending") || lower.includes("medium") || lower.includes("draft")) return "amber";
  if (lower.includes("high") || lower.includes("denied")) return "red";
  return "teal";
}

const statusToneClass: Record<string, string> = {
  green: "text-green",
  amber: "text-amber",
  red: "text-red",
  teal: "text-teal"
};

function Status({ children }: { children: string }) {
  return (
    <span
      className={`inline-flex items-center gap-1.5 min-h-6 px-2 rounded-full text-xs bg-white/[0.06] before:content-[''] before:w-[7px] before:h-[7px] before:rounded-full before:bg-current before:shadow-[0_0_12px_currentColor] ${statusToneClass[statusTone(children)]}`}
    >
      {children}
    </span>
  );
}

function formatDate(value?: string) {
  if (!value) return "Not dated";
  return new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric" }).format(new Date(value));
}

function formatMoney(value: string, currency: string) {
  return new Intl.NumberFormat("en-US", { style: "currency", currency }).format(Number(value));
}

function errorKind(error: unknown): WorkspaceError {
  if (error instanceof ApiProblemError && error.status === 401) return "unauthorized";
  if (error instanceof ApiProblemError && error.status === 403) return "forbidden";
  return "retryable";
}

export default function AmoebaApp({
  initialView,
  apiClient: apiClientOverride
}: {
  initialView: string;
  apiClient?: AmoebaApiClient;
}) {
  const apiClient = useApiClient(apiClientOverride);
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const pathnameSegments = pathname.split("/").filter(Boolean);
  // A two-segment path is a nested view when the pair names one — otherwise
  // the second segment is a record id. Asking `isView` rather than listing the
  // nested parents means adding one no longer needs this line edited, which is
  // how "reconciliation/work" fell through to its parent the first time.
  const nestedCandidate = pathnameSegments.slice(0, 2).join("/");
  const isNestedView = pathnameSegments.length > 1 && isView(nestedCandidate);
  const pathnameView = isNestedView ? nestedCandidate : (pathnameSegments[0] ?? initialView);
  const detailId = isNestedView ? pathnameSegments[2] ?? null : pathnameSegments[1] ?? null;
  const activeView = isView(pathnameView) ? pathnameView : "home";
  const [profile, setProfile] = useState<MeProfile | null>(null);
  const [memberships, setMemberships] = useState<BusinessMembership[] | null>(null);
  const [home, setHome] = useState<WorkspaceHome | null>(null);
  const [invoices, setInvoices] = useState<InvoiceSummary[] | null>(null);
  const [error, setError] = useState<WorkspaceError | null>(null);
  const [invoiceError, setInvoiceError] = useState<WorkspaceError | null>(null);
  const [loadingHome, setLoadingHome] = useState(false);
  const [loadingInvoices, setLoadingInvoices] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [invoiceAttempt, setInvoiceAttempt] = useState(0);
  const queryBusinessId = searchParams.get("business_id") ?? "all";
  const businesses = useMemo(() => memberships?.map(({ business }) => business) ?? [], [memberships]);
  const queryIsAuthorized = queryBusinessId === "all" || businesses.some((business) => business.id === queryBusinessId);
  const selectedBusinessId = queryIsAuthorized ? queryBusinessId : "all";
  // A business switch the URL has not caught up with yet: `from` is the query
  // value when the user switched. Until the query moves off it, the normalizer
  // below must not act, or an effect queued before the switch would rewrite
  // the URL from stale params and undo the user's choice.
  const pendingSwitch = useRef<{ from: string } | null>(null);

  useEffect(() => {
    let current = true;
    setError(null);
    setProfile(null);
    setMemberships(null);
    setHome(null);
    void Promise.all([
      apiClient.get<MeProfile>("/v1/me"),
      apiClient.get<BusinessMembership[]>("/v1/me/businesses")
    ])
      .then(([meResponse, membershipsResponse]) => {
        if (!current) return;
        setProfile(meResponse.data);
        setMemberships(membershipsResponse.data);
      })
      .catch((caught: unknown) => {
        if (current) setError(errorKind(caught));
      });
    return () => {
      current = false;
    };
  }, [apiClient, attempt]);

  useEffect(() => {
    if (!memberships) return;
    if (pendingSwitch.current) {
      if (pendingSwitch.current.from === queryBusinessId) return;
      pendingSwitch.current = null;
    }
    const authorized = queryBusinessId === "all" || memberships.some(({ business }) => business.id === queryBusinessId);
    const normalizedBusinessId = authorized ? queryBusinessId : "all";
    if (!searchParams.has("business_id") || normalizedBusinessId !== queryBusinessId) {
      const normalizedSearch = new URLSearchParams(searchParams.toString());
      normalizedSearch.set("business_id", normalizedBusinessId);
      router.replace(`${pathname}?${normalizedSearch.toString()}`);
    }
  }, [memberships, pathname, queryBusinessId, router, searchParams]);

  useEffect(() => {
    if (activeView === "customers" || activeView === "vendors" || activeView === "products") return;
    if (!memberships || memberships.length === 0) return;
    const authorized = selectedBusinessId === "all" || memberships.some(({ business }) => business.id === selectedBusinessId);
    if (!authorized) return;
    let current = true;
    setLoadingHome(true);
    setError(null);
    void apiClient
      .get<WorkspaceHome>(`/v1/workspace/home?business_id=${encodeURIComponent(selectedBusinessId)}`)
      .then((response) => {
        if (current) setHome(response.data);
      })
      .catch((caught: unknown) => {
        if (current) setError(errorKind(caught));
      })
      .finally(() => {
        if (current) setLoadingHome(false);
      });
    return () => {
      current = false;
    };
  }, [activeView, apiClient, memberships, selectedBusinessId]);

  useEffect(() => {
    if (activeView !== "invoices" || detailId || !memberships || memberships.length === 0) return;
    const authorized = selectedBusinessId === "all" || memberships.some(({ business }) => business.id === selectedBusinessId);
    if (!authorized) return;
    let current = true;
    setInvoices(null);
    setLoadingInvoices(true);
    setInvoiceError(null);
    void apiClient
      .get<InvoiceSummary[]>(`/v1/workspace/invoices?business_id=${encodeURIComponent(selectedBusinessId)}`)
      .then((response) => {
        if (current) setInvoices(response.data);
      })
      .catch((caught: unknown) => {
        if (current) setInvoiceError(errorKind(caught));
      })
      .finally(() => {
        if (current) setLoadingInvoices(false);
      });
    return () => {
      current = false;
    };
  }, [activeView, apiClient, detailId, invoiceAttempt, memberships, selectedBusinessId]);

  const activeBusiness = businesses.find((business) => business.id === selectedBusinessId);
  const businessLabel = selectedBusinessId === "all" ? "All Companies" : activeBusiness?.display_name ?? "All Companies";

  function navigate(view: View) {
    router.push(`${routeFor(view)}?business_id=${encodeURIComponent(selectedBusinessId)}`);
  }

  function switchBusiness(businessId: string) {
    if (businessId !== queryBusinessId) pendingSwitch.current = { from: queryBusinessId };
    setHome(null);
    setInvoices(null);
    router.replace(`${routeFor(activeView)}?business_id=${encodeURIComponent(businessId)}`);
  }

  if (error) {
    const copy = {
      unauthorized: ["Your session has expired", "Sign in again to continue to Amoeba."],
      forbidden: ["You do not have access to this workspace", "Ask an administrator to review your business membership."],
      retryable: ["We couldn’t load your workspace.", "The server may be temporarily unavailable."]
    }[error];
    return (
      <main className="grid place-items-center content-center min-h-screen p-8 text-center" role="alert">
        <AlertTriangle size={28} />
        <h1 className="mt-3.5">{copy[0]}</h1>
        <p className="text-muted leading-normal">{copy[1]}</p>
        {error === "retryable" ? (
          <Button variant="primary" type="button" onClick={() => setAttempt((value) => value + 1)}>
            <RefreshCw size={16} /> Retry workspace
          </Button>
        ) : null}
      </main>
    );
  }

  if (!profile || !memberships) {
    return <main className="grid place-items-center content-center min-h-screen p-8 text-center" aria-live="polite">Loading your workspace…</main>;
  }

  if (memberships.length === 0) {
    return (
      <main className="grid place-items-center content-center min-h-screen p-8 text-center">
        <Building2 size={30} />
        <h1 className="mt-3.5">No business workspaces yet</h1>
        <p className="text-muted leading-normal">Ask an administrator to add you to an active business workspace.</p>
      </main>
    );
  }

  /** Navigate to any path, carrying the selected business with it. */
  function navigateToPath(path: string, businessId: string, replace = false) {
    const [basePath, existingQuery] = path.split("?", 2) as [string, string | undefined];
    const params = new URLSearchParams(existingQuery ?? "");
    params.set("business_id", businessId);
    const url = `${basePath}?${params.toString()}`;
    if (replace) router.replace(url);
    else router.push(url);
  }

  const partyRole: PartyRole | null = activeView === "customers" ? "customer" : activeView === "vendors" ? "vendor" : null;
  const content = partyRole ? (
    detailId === "new" ? (
      <>
        <Header businessLabel={businessLabel} title={`Create ${partyRole}`} subtitle="Create this record in one concrete business workspace." />
        <PartyForm role={partyRole} businessId={selectedBusinessId} client={apiClient} onSuccess={(party) => navigateToPath(`/${partyRole === "customer" ? "customers" : "vendors"}/${party.id}`, selectedBusinessId, true)} onCancel={() => navigateToPath(`/${partyRole === "customer" ? "customers" : "vendors"}`, selectedBusinessId)} />
      </>
    ) : detailId ? (
      <PartyDetail role={partyRole} businessId={selectedBusinessId} partyId={detailId} businessLabel={businessLabel} client={apiClient} navigate={navigateToPath} />
    ) : (
      <PartyList role={partyRole} businessId={selectedBusinessId} businessLabel={businessLabel} client={apiClient} navigate={navigateToPath} />
    )
  ) : activeView === "products" ? (
    detailId === "new" ? (
      <>
        <Header businessLabel={businessLabel} title="Create product" subtitle="Create this record in one concrete business workspace." />
        <ProductForm businessId={selectedBusinessId} client={apiClient} onSuccess={(product) => navigateToPath(`/products/${product.id}`, selectedBusinessId, true)} onCancel={() => navigateToPath("/products", selectedBusinessId)} />
      </>
    ) : detailId ? (
      <ProductDetail businessId={selectedBusinessId} productId={detailId} businessLabel={businessLabel} client={apiClient} navigate={navigateToPath} />
    ) : (
      <ProductList businessId={selectedBusinessId} businessLabel={businessLabel} client={apiClient} navigate={navigateToPath} />
    )
  ) : activeView === "orders" ? (
    detailId === "new" ? (
      <>
        <Header businessLabel={businessLabel} title="New Quote" subtitle="Create a quote for a customer in this workspace." />
        <OrderForm
          businessId={selectedBusinessId}
          client={apiClient}
          navigate={navigateToPath}
          onSuccess={(order) => navigateToPath(`/orders/${order.id}`, selectedBusinessId, true)}
          onCancel={() => navigateToPath("/orders", selectedBusinessId)}
        />
      </>
    ) : detailId ? (
      <OrderDetail
        businessId={selectedBusinessId}
        orderId={detailId}
        businessLabel={businessLabel}
        client={apiClient}
        navigate={navigateToPath}
      />
    ) : (
      <OrderList
        businessId={selectedBusinessId}
        businessLabel={businessLabel}
        client={apiClient}
        navigate={navigateToPath}
      />
    )
  ) : activeView === "invoices" ? (
    detailId === "new" ? (
      <>
        <Header businessLabel={businessLabel} title="New Invoice" subtitle="Bill a customer directly, without an order behind it." />
        <InvoiceForm
          businessId={selectedBusinessId}
          client={apiClient}
          onSuccess={(invoice) => navigateToPath(`/invoices/${invoice.id}`, selectedBusinessId, true)}
          onCancel={() => navigateToPath("/invoices", selectedBusinessId)}
        />
      </>
    ) : detailId ? (
      <InvoiceDetail
        businessId={selectedBusinessId}
        invoiceId={detailId}
        businessLabel={businessLabel}
        client={apiClient}
        navigate={navigateToPath}
      />
    ) : (
      <InvoiceList
        businessId={selectedBusinessId}
        businessLabel={businessLabel}
        invoices={invoices}
        loading={loadingInvoices}
        error={invoiceError ? "Could not load invoices. Check your connection and try again." : null}
        onRetry={() => setInvoiceAttempt((value) => value + 1)}
        navigate={navigateToPath}
      />
    )
  ) : activeView === "bills" ? (
    detailId === "new" ? (
      <>
        <Header businessLabel={businessLabel} title="New Vendor Bill" subtitle="Record a bill from a vendor in this workspace." />
        <BillForm
          businessId={selectedBusinessId}
          client={apiClient}
          defaultVendorId={searchParams.get("vendor_id") ?? undefined}
          onSuccess={() => navigateToPath("/bills", selectedBusinessId)}
          onCancel={() => navigateToPath("/bills", selectedBusinessId)}
        />
      </>
    ) : detailId ? (
      <BillDetail
        businessId={selectedBusinessId}
        billId={detailId}
        businessLabel={businesses.find((b) => b.id === selectedBusinessId)?.display_name ?? ""}
        client={apiClient}
        navigate={navigateToPath}
      />
    ) : (
      <BillList
        businessId={selectedBusinessId}
        client={apiClient}
        navigate={navigateToPath}
      />
    )
  ) : activeView === "accounting" ? (
    <FinanceView
      businessId={selectedBusinessId}
      businessLabel={businessLabel}
      client={apiClient}
    />
  ) : activeView === "bank-accounts" ? (
    selectedBusinessId === "all" ? (
      <PickOneBusiness label="bank accounts" />
    ) : (
      <BankAccountsScreen businessId={selectedBusinessId} />
    )
  ) : activeView === "reconciliation" ? (
    selectedBusinessId === "all" ? (
      <PickOneBusiness label="reconciliation" />
    ) : (
      <ReconciliationStatusScreen
        businessId={selectedBusinessId}
        onOpenAccount={(bankAccountId) =>
          navigateToPath(`/reconciliation/import/${bankAccountId}`, selectedBusinessId)
        }
      />
    )
  ) : activeView === "reconciliation/import" ? (
    selectedBusinessId === "all" || !detailId ? (
      <PickOneBusiness label="statement import" />
    ) : (
      <StatementImportScreen
        businessId={selectedBusinessId}
        bankAccountId={detailId}
        onDone={() => navigate("reconciliation")}
      />
    )
  ) : activeView === "reconciliation/work" ? (
    selectedBusinessId === "all" ? (
      <PickOneBusiness label="reconciliation" />
    ) : (
      <ReconciliationWorkbenchScreen businessId={selectedBusinessId} />
    )
  ) : activeView === "journal" ? (
    selectedBusinessId === "all" ? (
      <PickOneBusiness label="journal" />
    ) : (
      <JournalScreen businessId={selectedBusinessId} />
    )
  ) : activeView === "general-ledger" ? (
    selectedBusinessId === "all" ? (
      <PickOneBusiness label="general ledger" />
    ) : (
      <GeneralLedgerScreen businessId={selectedBusinessId} />
    )
  ) : activeView === "review-queue" ? (
    selectedBusinessId === "all" ? (
      <PickOneBusiness label="review queue" />
    ) : (
      <>
        <Header businessLabel={businessLabel} title="Review Queue" subtitle="Documents held because their tax could not be resolved. Nothing here was rejected — each one is waiting on a decision." />
        <ReviewQueueScreen businessId={selectedBusinessId} />
      </>
    )
  ) : activeView === "tax-prep" ? (
    selectedBusinessId === "all" ? (
      <PickOneBusiness label="tax prep" />
    ) : (
      // TaxPrep titles itself, business eyebrow included.
      <TaxPrep businessId={selectedBusinessId} businessLabel={businessLabel} client={apiClient} navigate={navigateToPath} />
    )
  ) : activeView === "tax-periods" ? (
    selectedBusinessId === "all" ? (
      <PickOneBusiness label="tax periods" />
    ) : (
      // TaxPeriods titles itself, business eyebrow included, so a page header
      // here would just repeat the same words twice.
      <TaxPeriodsScreen businessId={selectedBusinessId} businessLabel={businessLabel} />
    )
  ) : activeView === "agents" || activeView === "agents/roster" ? (
    // `/agents/<agent_key>` arrives as view "agents" with a detail id.
    activeView === "agents" && detailId ? (
      <AgentDetail businessId={selectedBusinessId} businessLabel={businessLabel} agentKey={detailId} client={apiClient} navigate={navigateToPath} />
    ) : (
      <AgentRoster businessId={selectedBusinessId} businessLabel={businessLabel} client={apiClient} navigate={navigateToPath} />
    )
  ) : activeView === "agents/tasks" ? (
    <AgentTasks businessId={selectedBusinessId} businessLabel={businessLabel} client={apiClient} navigate={navigateToPath} />
  ) : activeView === "agents/runs" ? (
    detailId ? (
      <AgentRunTrace businessId={selectedBusinessId} businessLabel={businessLabel} runId={detailId} client={apiClient} navigate={navigateToPath} />
    ) : (
      <AgentRoster businessId={selectedBusinessId} businessLabel={businessLabel} client={apiClient} navigate={navigateToPath} />
    )
  ) : activeView === "agent-rules" ? (
    selectedBusinessId === "all" ? (
      <PickOneBusiness label="agent rules" />
    ) : (
      // AgentRules titles itself too.
      <AgentRulesScreen businessId={selectedBusinessId} />
    )
  ) : activeView === "settings/setup" ? (
    // Deployment-scoped, and deliberately routed before the workspace-home
    // gate: a deployment missing its Anthropic key must still be able to reach
    // the screen that says so.
    <SetupScreen client={apiClient} />
  ) : activeView === "home" ? (
    // Deliberately ahead of the workspace-home gate below. The briefing
    // fetches its own payload and says its own piece while it waits, and the
    // home screen is the first thing anyone sees: making it wait on a second
    // request that only the sidebar and the other views need would put a
    // spinner in front of the whole product.
    <HomeView
      businessLabel={businessLabel}
      navigateToPath={navigateToPath}
      businessId={selectedBusinessId}
      client={apiClient}
      onSearchNavigate={(view, id) =>
        navigateToPath(id ? `/${view}/${id}` : `/${view}`, selectedBusinessId)
      }
    />
  ) : loadingHome || !home ? (
    <Panel className="grid min-h-[220px] place-items-center text-muted" aria-live="polite">Loading {businessLabel}…</Panel>
  ) : activeView === "dashboard" ? (
    <DashboardView home={home} businessLabel={businessLabel} businessName={businessName} />
  ) : activeView === "businesses" ? (
    <BusinessesPreview businesses={businesses} businessLabel={businessLabel} />
  ) : activeView === "agents/connections" ? (
    <AgentConnectionsScreen businessLabel={businessLabel} businessId={selectedBusinessId} />
  ) : activeView === "agents/keys" ? (
    <AgentKeysScreen businessLabel={businessLabel} client={apiClient} onOpenSetup={() => navigate("settings/setup")} />
  ) : activeView === "settings/people" ? (
    <>
      <AgentScreenHeader
        businessLabel={businessLabel}
        title="People"
        subtitle="Who belongs to this business, and the role each of them holds."
        accent="amber"
      />
      <Members businessId={selectedBusinessId} />
    </>
  ) : activeView === "settings/permissions" ? (
    <>
      <AgentScreenHeader
        businessLabel={businessLabel}
        title="Permissions"
        subtitle="Which roles may write to this business, and who holds them."
        accent="amber"
      />
      <RolePermissions businessId={selectedBusinessId} />
    </>
  ) : activeView === "approvals" ? (
    selectedBusinessId === "all" ? (
      <PickOneBusiness label="approvals" />
    ) : (
      // `/approvals/<kind>/<id>` opens that item directly.
      <ApprovalCenter businessId={selectedBusinessId} businessLabel={businessLabel} client={apiClient} navigate={navigateToPath} initialItem={detailId && pathnameSegments[2] ? { kind: detailId, id: pathnameSegments[2] } : undefined} />
    )
  ) : activeView === "audit-logs" ? (
    selectedBusinessId === "all" ? (
      <PickOneBusiness label="audit log" />
    ) : (
      <AuditLog businessId={selectedBusinessId} businessLabel={businessLabel} client={apiClient} />
    )
  ) : activeView === "automations" ? (
    // Titles itself, and says its own piece when no single business is chosen.
    <Automations businessId={selectedBusinessId} businessLabel={businessLabel} client={apiClient} navigate={navigateToPath} />
  ) : detailId ? (
    <ModuleDetailPreview view={activeView} businessLabel={businessLabel} navigate={navigate} />
  ) : (
    <ModulePreview
      view={activeView}
      businessLabel={businessLabel}
      home={home}
      businessName={businessName}
      activeBusiness={activeBusiness}
      invoices={invoices}
      loadingInvoices={loadingInvoices}
      invoiceError={invoiceError}
      retryInvoices={() => setInvoiceAttempt((value) => value + 1)}
    />
  );

  function businessName(id: string) {
    return businesses.find((business) => business.id === id)?.display_name ?? "Unknown business";
  }

  return (
    <div className="grid grid-cols-[250px_minmax(0,1fr)] gap-3.5 items-start min-h-screen">
      <aside className="sticky top-0 h-screen overflow-y-auto overscroll-contain px-4 py-[22px] border-r border-line bg-[linear-gradient(180deg,#071013_0%,#05090b_100%)]">
        <div className="flex items-center gap-3 mb-[26px] text-[21px] font-[760]"><span className="relative grid place-items-center w-[34px] h-[34px] max-[980px]:mx-auto rounded-full border border-teal/70 text-teal shadow-[0_0_22px_rgba(40,214,192,0.22)]"><span aria-hidden="true" className="w-3.5 h-3.5 border-2 border-current rounded-[42%_58%_49%_51%]" /></span><span>Amoeba</span></div>
        <SidebarNav
          items={nav}
          preferences={home?.nav_preferences ?? null}
          // Best-effort: the sidebar has already moved on screen, and a failed
          // save must not interrupt what the person was doing.
          onPreferencesChange={(preferences) =>
            apiClient.put("/v1/me/nav-preferences", preferences).catch(() => undefined)
          }
          groups={["Core", "Sales", "Purchases", "Banking", "Books", "Tax", "Operating", "Governance"]}
          activeView={activeView}
          onNavigate={navigate}
          childrenFor={(view) =>
            view === "agents"
              ? [
                  { view: "agents/roster", label: "Roster", icon: Bot },
                  { view: "agents/tasks", label: "Tasks", icon: ListChecks },
                  { view: "agents/connections", label: "Connections", icon: Plug },
                  { view: "agents/keys", label: "API Keys", icon: KeyRound }
                ]
              : view === "reconciliation"
                ? [{ view: "reconciliation/work", label: "Reconcile", icon: Scale }]
                : view === "settings"
                  ? [
                      { view: "settings/people", label: "People", icon: UserRound },
                      { view: "settings/permissions", label: "Permissions", icon: ShieldCheck },
                      { view: "settings/setup", label: "Setup", icon: Wrench }
                    ]
                  : null
          }
        />
        <div className="mt-6 pt-[10px] border-t border-teal/[0.12]">
          <button className="flex items-center gap-[9px] w-full h-9 mb-1.5 px-2.5 rounded text-left border border-transparent text-[#afc1c3] bg-transparent disabled:cursor-not-allowed disabled:opacity-[0.58]" disabled><HelpCircle size={17} />Help <small>Preview</small></button>
          <div className="p-3 rounded border border-line bg-[rgba(12,20,24,0.9)] shadow-panel">
            <strong className="block">{businessLabel}</strong>
            <span className="block mt-1 text-muted text-xs">{selectedBusinessId === "all" ? "Authorized rollup" : activeBusiness?.business_type ?? "Business workspace"}</span>
          </div>
        </div>
      </aside>
      <section className="min-w-0">
        <header className={`sticky top-0 z-4 grid grid-cols-[minmax(190px,260px)_minmax(220px,1fr)_auto] gap-3.5 items-center h-[72px] px-[22px] border-b border-line backdrop-blur-[14px] ${activeView === "home" ? "bg-[rgba(3,8,10,0.88)]" : "bg-[rgba(5,9,11,0.86)]"}`} aria-label="Workspace toolbar">
          <select className="min-h-[38px] min-w-[230px] px-3 rounded border border-line text-text bg-panel" value={selectedBusinessId} aria-label="Business switcher" onChange={(event) => switchBusiness(event.target.value)}>
            <option value="all">All Companies</option>
            {businesses.map((business) => <option value={business.id} key={business.id}>{business.display_name}</option>)}
          </select>
          <div className="inline-flex items-center gap-2.5 rounded min-h-10 px-3.5 border border-[rgba(117,205,197,0.22)] bg-[rgba(12,20,24,0.86)]">
            <Activity size={18} />
            <span className="flex flex-col"><small className="text-muted text-[11px]">Data source</small><strong>Live Amoeba workspace</strong></span>
            <span className="inline-block w-2 h-2 rounded-full bg-green shadow-[0_0_12px_rgba(85,212,127,0.8)]" />
          </div>
          <div className="flex items-center justify-end gap-2 min-w-0" aria-label="Workspace controls">
            <button className="grid place-items-center w-10 h-10 rounded border border-transparent text-text bg-transparent hover:border-line hover:bg-white/[0.04]" onClick={() => navigate("approvals")} aria-label="Open approvals"><Bell size={19} /></button>
            <button className="inline-flex items-center gap-2.5 rounded h-[42px] pl-2 pr-3 border border-line text-text bg-[rgba(12,20,24,0.82)]" onClick={() => navigate("settings")}>
              <span className="grid place-items-center w-7 h-7 rounded-full border border-white/[0.16] text-cyan bg-cyan/10"><UserRound size={18} /></span>{profile.display_name}
            </button>
          </div>
        </header>
        <main className={activeView === "home" ? "px-7 pt-[18px] pb-7" : "p-[22px]"}>{content}</main>
      </section>
    </div>
  );
}

function Header({ businessLabel, title, subtitle, actions }: { businessLabel: string; title: string; subtitle: string; actions?: ReactNode }) {
  return (
    <div className="flex items-start justify-between gap-[18px] mb-[18px]">
      <div>
        <div className="text-teal text-xs font-bold uppercase">{businessLabel}</div>
        <h1>{title}</h1>
        <p className="text-muted leading-normal">{subtitle}</p>
      </div>
      {actions ? <div className="flex flex-wrap gap-2 mt-3.5">{actions}</div> : null}
    </div>
  );
}

function Metric({ label, value, caption, sourceLabel = "Live from workspace" }: { label: string; value: string; caption: string; sourceLabel?: string }) {
  return (
    <article className="min-h-[118px] p-[15px] border border-line rounded bg-[rgba(12,20,24,0.9)] shadow-panel">
      <div className="flex items-center justify-between gap-3 text-muted text-xs"><span>{label}</span><Status>{caption}</Status></div>
      <div className="my-3 mb-2 text-[28px] font-[760]">{value}</div>
      <div className="flex items-center gap-1.5 mt-3 text-muted text-xs"><Activity size={15} /> {sourceLabel}</div>
    </article>
  );
}

/**
 * The home screen: Ask Amoeba, and the Captain's Briefing under it.
 *
 * The briefing fetches its own payload rather than taking `WorkspaceHome`.
 * `GET /v1/workspace/home` counts inventory — products, orders — and that is
 * the screen this replaced; the two have nothing in common beyond the route
 * they hang off, so sharing a response shape would only tie them together.
 */
function HomeView({
  businessLabel,
  navigateToPath,
  businessId,
  client,
  onSearchNavigate
}: {
  businessLabel: string;
  /** Any app path, carrying the selected business — `navigateToPath`. */
  navigateToPath: (path: string, businessId: string) => void;
  businessId: string;
  client: AmoebaApiClient;
  /** A search hit knows its record id, so it can land on the row, not the list. */
  onSearchNavigate: (view: string, id?: string) => void;
}) {
  return (
    <div className="grid gap-3.5 max-w-[1740px] mx-auto">
      <section className="grid justify-items-center gap-2.5 pt-0.5">
        <WorkspaceSearch businessId={businessId} client={client} navigate={onSearchNavigate} />
      </section>
      <Briefing
        businessId={businessId}
        businessLabel={businessLabel}
        client={client}
        navigate={navigateToPath}
      />
    </div>
  );
}


function DashboardView({ home, businessLabel, businessName }: { home: WorkspaceHome; businessLabel: string; businessName: (id: string) => string }) {
  return (
    <>
      <Header businessLabel={businessLabel} title="Dashboard" subtitle="Authorized operating metrics and recent records from the current workspace scope." />
      <div className="grid gap-3.5 items-start grid-cols-4">
        <Metric label="Products & services" value={String(home.metrics.products)} caption="Current scope" />
        <Metric label="Orders" value={String(home.metrics.orders)} caption="Current scope" />
        <Metric label="Open invoices" value={String(home.metrics.open_invoices)} caption="Needs review" />
        <Metric label="Pending approvals" value={String(home.metrics.pending_approvals)} caption="Human-in-loop" />
      </div>
      <div className="grid gap-3.5 items-start mt-3.5 grid-cols-[minmax(0,1.4fr)_minmax(320px,0.6fr)]">
        <RecentOrders home={home} businessName={businessName} />
        <RecentActivity home={home} businessName={businessName} />
      </div>
    </>
  );
}

function RecentOrders({ home, businessName }: { home: WorkspaceHome; businessName: (id: string) => string }) {
  return (
    <Panel>
      <div className="flex items-center justify-between gap-3 mb-3 text-[#f0f6f5] text-sm font-extrabold uppercase">Recent Orders</div>
      {home.recent_orders.length === 0 ? <p className="text-muted leading-normal">No orders in this scope.</p> : (
        <Table>
          <thead><tr><Th>Order</Th><Th>Business</Th><Th>Date</Th><Th>Total</Th><Th>Status</Th></tr></thead>
          <tbody>{home.recent_orders.map((order) => (
            <tr key={order.id}>
              <Td>{order.order_number}</Td>
              <Td>{businessName(order.business_id)}</Td>
              <Td>{formatDate(order.order_date)}</Td>
              <Td>{formatMoney(order.total, order.currency)}</Td>
              <Td><Status>{order.status}</Status></Td>
            </tr>
          ))}</tbody>
        </Table>
      )}
    </Panel>
  );
}

function RecentActivity({ home, businessName }: { home: WorkspaceHome; businessName: (id: string) => string }) {
  return (
    <Panel>
      <div className="flex items-center justify-between gap-3 mb-3 text-[#f0f6f5] text-sm font-extrabold uppercase">Recent Activity</div>
      {home.recent_activity.length === 0 ? <p className="text-muted leading-normal">No recent audit activity in this scope.</p> : home.recent_activity.map((activity) => (
        <div className="grid grid-cols-[88px_minmax(0,1fr)] gap-3 items-start py-2.5 pl-3 border-l border-teal/[0.22]" key={activity.id}>
          <div className="text-muted text-xs">{formatDate(activity.occurred_at)}</div>
          <div><strong>{activity.action_key}</strong><div className="text-muted leading-normal">{activity.actor_type} · {businessName(activity.business_id)}</div><Status>{activity.risk_level}</Status></div>
        </div>
      ))}
    </Panel>
  );
}

function BusinessesPreview({ businesses, businessLabel }: { businesses: Business[]; businessLabel: string }) {
  return (
    <>
      <Header businessLabel={businessLabel} title="Business Workspaces" subtitle="Your authorized business directory. Workspace creation is not yet available in this interface." actions={<span className="inline-flex items-center min-h-[30px] px-2.5 rounded-full border border-amber/[0.35] text-amber bg-amber/[0.08] text-xs font-bold whitespace-nowrap">Preview · Read-only</span>} />
      <div className="grid gap-3.5 items-start grid-cols-[minmax(0,1fr)_minmax(320px,0.42fr)]">
        <Panel>
          <h2>Workspace Registry</h2>
          <div className="grid gap-3.5 items-start grid-cols-3">
            {businesses.map((business) => (
              <article className="border border-line rounded bg-[rgba(12,20,24,0.9)] shadow-panel p-4" key={business.id}>
                <div className="flex items-center justify-between gap-3 text-muted text-xs"><span>{business.business_type ?? "Business"}</span><Status>{business.status}</Status></div>
                <h3>{business.display_name}</h3>
                <p className="text-muted leading-normal">{business.legal_name}</p>
                <div className="flex flex-wrap gap-[7px] mt-2.5">
                  <Pill>{business.country_code}</Pill>
                  <Pill>{business.base_currency}</Pill>
                  <Pill>{business.timezone}</Pill>
                </div>
              </article>
            ))}
          </div>
        </Panel>
        <Panel>
          <h2>Create Business</h2>
          <p className="text-muted leading-normal">Business creation requires a supported server workflow and authorization policy.</p>
          <Button variant="primary" type="button" disabled>Create workspace</Button>
        </Panel>
      </div>
    </>
  );
}

function ModulePreview({
  view,
  businessLabel,
  home,
  businessName,
  activeBusiness,
  invoices,
  loadingInvoices,
  invoiceError,
  retryInvoices
}: {
  view: View;
  businessLabel: string;
  home: WorkspaceHome;
  businessName: (id: string) => string;
  activeBusiness?: Business;
  invoices: InvoiceSummary[] | null;
  loadingInvoices: boolean;
  invoiceError: WorkspaceError | null;
  retryInvoices: () => void;
}) {
  switch (view) {
    case "websites":
      return <WebsitesPreview businessLabel={businessLabel} />;
    case "products":
      return <RegistryPreview businessLabel={businessLabel} title="Products and Services" subtitle="Catalog records will appear here after an authorized product endpoint is integrated." section="Catalog" action="Generate product copy" columns={["Product", "Business", "SKU", "Price", "Status", "AI score"]} metric={`${home.metrics.products} products reported by workspace`} />;
    case "customers":
      return <RegistryPreview businessLabel={businessLabel} title="Customer CRM" subtitle="Customer profiles require a tenant-scoped CRM read contract." section="Customer Directory" action="Create customer" columns={["Name", "Email", "Business", "Relationship", "Lifetime value", "AI sentiment"]} />;
    case "orders":
      return <OrdersPreview businessLabel={businessLabel} home={home} businessName={businessName} />;
    case "invoices":
      return <InvoicesPreview businessLabel={businessLabel} home={home} invoices={invoices} loading={loadingInvoices} error={invoiceError} retry={retryInvoices} />;
    case "accounting":
      return <AccountingPreview businessLabel={businessLabel} home={home} />;
    case "documents":
      return <RegistryPreview businessLabel={businessLabel} title="Documents" subtitle="Documents will remain empty until secure metadata and download endpoints are available." section="Document Vault" action="Upload document" columns={["File", "Type", "Business", "Linked record", "Security", "AI summary"]} />;
    case "settings":
      return <SettingsPreview businessLabel={businessLabel} activeBusiness={activeBusiness} />;
    default:
      return null;
  }
}

function PreviewHeader({ businessLabel, title, subtitle, actions }: { businessLabel: string; title: string; subtitle: string; actions: string[] }) {
  return (
    <Header
      businessLabel={businessLabel}
      title={title}
      subtitle={subtitle}
      actions={
        <>
          <span className="inline-flex items-center min-h-[30px] px-2.5 rounded-full border border-amber/[0.35] text-amber bg-amber/[0.08] text-xs font-bold whitespace-nowrap">Preview · Read-only</span>
          {actions.map((action) => <Button variant={action.includes("Reject") ? "danger" : "primary"} type="button" disabled key={action}>{action}</Button>)}
        </>
      }
    />
  );
}

function EmptyTable({ columns, copy }: { columns: string[]; copy: string }) {
  return (
    <Table>
      <thead><tr>{columns.map((column) => <Th key={column}>{column}</Th>)}</tr></thead>
      <tbody><tr><Td className="min-h-[150px] p-[34px_16px] text-muted text-center" colSpan={columns.length}><ShieldCheck size={20} className="block mx-auto mb-2" /><strong className="block mx-auto mb-2 text-text">No fabricated records</strong><span className="block mx-auto mb-2">{copy}</span></Td></tr></tbody>
    </Table>
  );
}

function WebsitesPreview({ businessLabel }: { businessLabel: string }) {
  return (
    <>
      <PreviewHeader businessLabel={businessLabel} title="Website System" subtitle="Structured website publishing remains visible while content and deployment reads are integrated." actions={["Publish website"]} />
      <div className="grid gap-3.5 items-stretch grid-cols-[minmax(0,1fr)_minmax(320px,0.42fr)] max-[1320px]:grid-cols-[minmax(0,1fr)]">
        <Panel>
          <h2>Website Preview</h2>
          <div className="min-h-[320px] p-6 rounded border border-teal/[0.22] bg-[linear-gradient(135deg,rgba(40,214,192,0.11),rgba(85,212,127,0.045))]">
            <div className="grid grid-cols-[minmax(0,1fr)_200px] gap-5 items-center">
              <div><div className="text-teal text-xs font-bold uppercase">Server-backed content required</div><h3 className="text-[30px] font-[760]">Website canvas ready.</h3><p className="text-muted leading-normal">No draft, domain, product, or publishing status is invented in preview mode.</p></div>
              <div className="w-[180px] h-[140px] rounded-[8px] border border-white/[0.08] bg-[linear-gradient(0deg,#886c45_0_18px,transparent_18px),linear-gradient(90deg,transparent_0_22px,#9f7b4d_22px_36px,transparent_36px_142px,#9f7b4d_142px_156px,transparent_156px),linear-gradient(#c09359,#7b5831)] opacity-[0.42] grayscale-[0.7]" aria-hidden="true" />
            </div>
          </div>
        </Panel>
        <Panel>
          <h2>Website Inventory</h2>
          <EmptyTable columns={["Website", "Domain", "Pages", "Status", "Last deploy"]} copy="Connect an authorized website read endpoint to populate this inventory." />
        </Panel>
      </div>
    </>
  );
}

function RegistryPreview({ businessLabel, title, subtitle, section, action, columns, metric }: { businessLabel: string; title: string; subtitle: string; section: string; action: string; columns: string[]; metric?: string }) {
  return (
    <>
      <PreviewHeader businessLabel={businessLabel} title={title} subtitle={subtitle} actions={[action]} />
      <div className="grid gap-3.5 items-stretch grid-cols-[minmax(0,1fr)_minmax(320px,0.42fr)] max-[1320px]:grid-cols-[minmax(0,1fr)]">
        <Panel className="min-w-0">
          <h2>{section}</h2>
          <EmptyTable columns={columns} copy={`No server-backed ${section.toLowerCase()} records are available in this scope.`} />
        </Panel>
        <Panel as="aside" className="min-h-[220px]">
          <h2>Scope Contract</h2>
          <div className="grid place-items-center w-[54px] h-[54px] my-3 rounded-full border border-teal/[0.34] text-teal bg-teal/[0.08] shadow-[0_0_24px_rgba(40,214,192,0.12)]"><ShieldCheck size={26} /></div>
          <p className="text-muted leading-normal">{metric ?? "This registry stays empty until tenant-scoped reads, authorization, and detail routes are supported."}</p>
          <div className="flex flex-wrap gap-[7px] mt-2.5"><Pill>Authorized scope</Pill><Pill>No local snapshot</Pill><Pill>Read-only</Pill></div>
        </Panel>
      </div>
    </>
  );
}

function OrdersPreview({ businessLabel, home, businessName }: { businessLabel: string; home: WorkspaceHome; businessName: (id: string) => string }) {
  return (
    <>
      <PreviewHeader businessLabel={businessLabel} title="Orders" subtitle="Recent orders come from the authorized workspace rollup; order creation and invoice generation remain unavailable." actions={["Generate invoice"]} />
      <div className="grid gap-3.5 items-stretch grid-cols-[minmax(0,1fr)_minmax(320px,0.42fr)] max-[1320px]:grid-cols-[minmax(0,1fr)]">
        <Panel>
          <h2>Order Queue</h2>
          {home.recent_orders.length ? (
            <Table><thead><tr><Th>Order</Th><Th>Business</Th><Th>Date</Th><Th>Total</Th><Th>Status</Th></tr></thead><tbody>{home.recent_orders.map((order) => <tr key={order.id}><Td>{order.order_number}</Td><Td>{businessName(order.business_id)}</Td><Td>{formatDate(order.order_date)}</Td><Td>{formatMoney(order.total, order.currency)}</Td><Td><Status>{order.status}</Status></Td></tr>)}</tbody></Table>
          ) : <EmptyTable columns={["Order", "Business", "Date", "Total", "Status"]} copy="No recent orders were returned for this scope." />}
        </Panel>
        <Panel className="min-h-[220px]"><h2>Order Detail</h2><p className="text-muted leading-normal">Select a server-backed order after the order-detail endpoint is integrated.</p><Button variant="ghost" disabled type="button">Summarize order</Button></Panel>
      </div>
    </>
  );
}

function InvoicesPreview({
  businessLabel,
  home,
  invoices,
  loading,
  error,
  retry
}: {
  businessLabel: string;
  home: WorkspaceHome;
  invoices: InvoiceSummary[] | null;
  loading: boolean;
  error: WorkspaceError | null;
  retry: () => void;
}) {
  return (
    <>
      <PreviewHeader businessLabel={businessLabel} title="Invoices" subtitle="Imported invoice records from the authorized workspace. Payment mutations remain unavailable during UAT." actions={["Create payment link", "Mark paid"]} />
      <div className="grid gap-3.5 items-stretch grid-cols-[minmax(0,1fr)_minmax(320px,0.42fr)] max-[1320px]:grid-cols-[minmax(0,1fr)]">
        <Panel>
          <h2>Invoice Queue</h2>
          {loading || !invoices ? (
            error ? (
              <div className="grid min-h-[230px] max-w-[680px] items-center justify-items-start content-center text-center" role="alert">
                <AlertTriangle size={24} />
                <strong>Invoices could not be loaded</strong>
                <p className="max-w-[430px] text-muted leading-normal">Retry the authorized invoice read.</p>
                <Button variant="ghost" type="button" onClick={retry}><RefreshCw size={16} /> Retry invoices</Button>
              </div>
            ) : <p className="text-muted leading-normal" aria-live="polite">Loading invoices…</p>
          ) : invoices.length ? (
            <Table>
              <thead><tr><Th>Invoice</Th><Th>Business</Th><Th>Customer</Th><Th>Total</Th><Th>Amount due</Th><Th>Due date</Th><Th>Status</Th></tr></thead>
              <tbody>{invoices.map((invoice) => (
                <tr key={invoice.id}>
                  <Td>{invoice.invoice_number}</Td>
                  <Td>{invoice.business_name}</Td>
                  <Td>{invoice.customer_name ?? "Unknown customer"}</Td>
                  <Td>{formatMoney(invoice.total, invoice.currency)}</Td>
                  <Td>{formatMoney(invoice.amount_due, invoice.currency)}</Td>
                  <Td>{formatDate(invoice.due_date ?? undefined)}</Td>
                  <Td><Status>{invoice.status}</Status></Td>
                </tr>
              ))}</tbody>
            </Table>
          ) : <EmptyTable columns={["Invoice", "Business", "Customer", "Total", "Amount due", "Due date", "Status"]} copy="No invoices were returned for this authorized scope." />}
        </Panel>
        <Panel className="min-h-[220px]"><div className="flex items-center justify-between gap-3 text-muted text-xs"><span>Live workspace metric</span><Status>Read only</Status></div><div className="my-3 mb-2 text-[28px] font-[760]">{home.metrics.open_invoices}</div><h2>Open invoices</h2><p className="text-muted leading-normal">This count comes from the workspace summary. It cannot be used to fabricate invoice records.</p></Panel>
      </div>
    </>
  );
}

function AccountingPreview({ businessLabel, home }: { businessLabel: string; home: WorkspaceHome }) {
  return (
    <>
      <PreviewHeader businessLabel={businessLabel} title="Accounting" subtitle="A read-only financial operating surface with no invented balances, tax estimates, or transactions." actions={["Reconcile transactions"]} />
      <Panel>
        <h2>Financial Overview</h2>
        <div className="grid gap-3.5 items-start grid-cols-4 max-[1320px]:grid-cols-2 mt-3"><Metric label="Open invoices" value={String(home.metrics.open_invoices)} caption="Workspace count" /><Metric label="Orders" value={String(home.metrics.orders)} caption="Workspace count" /><Metric label="Posted revenue" value="—" caption="Endpoint required" sourceLabel="Source endpoint required" /><Metric label="Expenses" value="—" caption="Endpoint required" sourceLabel="Source endpoint required" /></div>
      </Panel>
      <Panel className="mt-3.5"><h2>Reconciliation Queue</h2><EmptyTable columns={["Date", "Source", "Amount", "Category", "Tax category", "Status"]} copy="No tenant-scoped transaction endpoint is integrated." /></Panel>
    </>
  );
}

function AgentScreenHeader({ businessLabel, title, subtitle, accent = "teal" }: { businessLabel: string; title: string; subtitle: string; accent?: "purple" | "teal" | "amber" }) {
  const accentClass = { purple: "text-[#9b7cff]", teal: "text-teal", amber: "text-amber" }[accent];
  return <div className="mb-[18px]"><div className={`${accentClass} text-xs font-bold uppercase tracking-[0.07em]`}>AI Agents · {businessLabel}</div><h1>{title}</h1><p className="text-muted leading-normal">{subtitle}</p></div>;
}

function AgentConnectionsScreen({ businessLabel, businessId }: { businessLabel: string; businessId: string }) {
  return <>
    <AgentScreenHeader businessLabel={businessLabel} title="Connections" subtitle="All integrations for this workspace — connected or awaiting configuration." />
    {/* Stripe is real: it reads its state from the API and the key it takes is
        verified against Stripe before it is stored. The rows below it are still
        placeholders, and say so rather than showing a status they do not know. */}
    <StripeConnection businessId={businessId} />
    {/* Deployment-scoped rather than per-business: the scheduler secret
        belongs to the instance, so this panel looks the same whichever
        business is selected. */}
    <SchedulerSetup apiBaseUrl={process.env.NEXT_PUBLIC_AMOEBA_API_URL} />
    <Panel><div className="grid gap-2">
      <ConnectionRow icon="📧" name="Gmail" detail="bills@example.com · OAuth 2.0 · Pub/Sub watch active" status="Connected" action="Disconnect" />
      <ConnectionRow icon="📊" name="QuickBooks" detail="Accounting sync · Coming soon" status="Not available yet" muted />
    </div></Panel>
  </>;
}

function ConnectionRow({ icon, name, detail, status, action, muted }: { icon: string; name: string; detail: string; status: string; action?: string; muted?: boolean }) {
  return <div className={`flex items-center justify-between gap-3 p-2.5 rounded border border-teal/[0.16] bg-[#0d2029] ${muted ? "opacity-60" : ""}`}><div className="flex items-center gap-2.5"><span className="grid place-items-center w-7 h-7 rounded-[6px] bg-[#1a3040] text-sm">{icon}</span><div><strong className="text-sm">{name}</strong><p className="m-0 mt-0.5 text-muted text-xs">{detail}</p></div></div><div className="flex items-center gap-2"><Status>{status}</Status>{action ? <Button variant="danger" type="button" disabled>{action}</Button> : null}</div></div>;
}

function AgentKeysScreen({ businessLabel, client, onOpenSetup }: { businessLabel: string; client: AmoebaApiClient; onOpenSetup: () => void }) {
  return <>
    <AgentScreenHeader businessLabel={businessLabel} title="API Keys" subtitle="The AI provider key agents run on. It is managed on the Setup screen." accent="amber" />
    <AgentProviderKey client={client} onOpenSetup={onOpenSetup} />
  </>;
}

function SettingsPreview({ businessLabel, activeBusiness }: { businessLabel: string; activeBusiness?: Business }) {
  const { signOut } = useSession();

  return (
    <>
      <PreviewHeader businessLabel={businessLabel} title="Settings" subtitle="Manage workspace identity and integrations." actions={["Save settings"]} />
      <div className="grid gap-3.5 items-stretch grid-cols-[minmax(0,1fr)_minmax(320px,0.42fr)] max-[1320px]:grid-cols-[minmax(0,1fr)]">
        <Panel><h2>Workspace Settings</h2><div className="grid grid-cols-[minmax(0,1fr)_auto] gap-2.5 mt-3"><label className="grid gap-2 text-muted text-xs">Display name<Input disabled value={activeBusiness?.display_name ?? businessLabel} readOnly /></label><label className="grid gap-2 text-muted text-xs">Base currency<Input disabled value={activeBusiness?.base_currency ?? "Multiple"} readOnly /></label><label className="grid gap-2 text-muted text-xs">Timezone<Input disabled value={activeBusiness?.timezone ?? "Multiple workspaces"} readOnly /></label></div></Panel>
        <Panel><h2>Integration Status</h2><div className="grid gap-[9px]"><div className="grid grid-cols-[26px_minmax(0,1fr)_auto] gap-2.5 items-center p-[9px] rounded border border-[rgba(117,205,197,0.12)] bg-white/[0.025]"><span className="grid place-items-center w-6 h-6 rounded-full text-teal bg-teal/[0.12]">1</span><div><strong>Payments</strong><div className="text-muted leading-normal">Status endpoint required</div></div><Status>Preview</Status></div><div className="grid grid-cols-[26px_minmax(0,1fr)_auto] gap-2.5 items-center p-[9px] rounded border border-[rgba(117,205,197,0.12)] bg-white/[0.025]"><span className="grid place-items-center w-6 h-6 rounded-full text-teal bg-teal/[0.12]">2</span><div><strong>Publishing</strong><div className="text-muted leading-normal">Status endpoint required</div></div><Status>Preview</Status></div><div className="grid grid-cols-[26px_minmax(0,1fr)_auto] gap-2.5 items-center p-[9px] rounded border border-[rgba(117,205,197,0.12)] bg-white/[0.025]"><span className="grid place-items-center w-6 h-6 rounded-full text-teal bg-teal/[0.12]">3</span><div><strong>Approval rules</strong><div className="text-muted leading-normal">Policy endpoint required</div></div><Status>Preview</Status></div></div></Panel>
      </div>
      <Panel>
        <h2>Account</h2>
        <p className="text-muted leading-normal">Sign out of your Amoeba workspace session.</p>
        <Button
          variant="danger"
          type="button"
          onClick={() => void signOut()}
        >
          Sign out
        </Button>
      </Panel>
    </>
  );
}

const detailLabels: Partial<Record<View, string>> = {
  websites: "Website",
  products: "Product",
  customers: "Customer",
  orders: "Order",
  invoices: "Invoice",
  accounting: "Transaction",
  "tax-prep": "Tax item",
  agents: "Agent",
  automations: "Automation",
  documents: "Document",
  approvals: "Approval",
  "audit-logs": "Audit event",
  settings: "Setting"
};

function ModuleDetailPreview({ view, businessLabel, navigate }: { view: View; businessLabel: string; navigate: (view: View) => void }) {
  const label = detailLabels[view] ?? "Record";
  return (
    <div className="grid gap-3.5 max-w-[1320px] mx-auto">
      <button className="justify-self-start min-h-[34px] px-2.5 rounded border border-[rgba(117,205,197,0.18)] text-[#c8d7d8] bg-[rgba(16,27,32,0.62)] hover:border-teal/40 hover:text-text" type="button" onClick={() => navigate(view)}>Back to {viewTitles[view]}</button>
      <section className="grid grid-cols-[minmax(0,1fr)_auto] gap-[18px] items-start p-[22px] rounded border border-teal/[0.34] bg-[linear-gradient(90deg,rgba(40,214,192,0.08),transparent_48%),rgba(8,18,21,0.94)] shadow-panel">
        <div><div className="text-teal text-xs font-bold uppercase">{businessLabel} · Read-only detail</div><h1>{label} record unavailable</h1><p className="text-muted leading-normal">A tenant-authorized, server-backed detail endpoint is required before this record can be displayed.</p></div>
        <span className="inline-flex items-center min-h-[30px] px-2.5 rounded-full border border-amber/[0.35] text-amber bg-amber/[0.08] text-xs font-bold whitespace-nowrap">Preview · Read-only</span>
      </section>
      <div className="grid grid-cols-2 gap-3.5 items-start"><Panel className="min-h-[186px] col-span-full"><h2>Record contract</h2><p className="text-muted leading-normal">No seed record, browser snapshot, financial mutation, approval, or audit event has been created for this route.</p></Panel><Panel className="min-h-[186px]"><h2>Available actions</h2><Button variant="primary" disabled type="button">Unavailable in preview</Button></Panel></div>
    </div>
  );
}
