"use client";

import type { ReactNode } from "react";
import { AlertTriangle, ChevronRight, Loader2 } from "lucide-react";
import { Panel } from "@/components/ui/Panel";

/** Navigate to an app path, carrying the business — AmoebaApp's `navigateToPath`. */
export type Navigate = (path: string, businessId: string) => void;

/** The one `<h1>` on every agent route. */
export function AgentsHeader({
  businessLabel,
  title,
  subtitle,
  actions
}: {
  businessLabel: string;
  title: string;
  subtitle?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <div className="flex items-start justify-between gap-[18px] mb-[18px]">
      <div className="min-w-0">
        <div className="text-[#9b7cff] text-xs font-bold uppercase tracking-[0.07em]">
          AI Agents · {businessLabel}
        </div>
        <h1 className="wrap-anywhere">{title}</h1>
        {subtitle ? <p className="text-muted leading-normal">{subtitle}</p> : null}
      </div>
      {actions ? <div className="flex flex-wrap gap-2 mt-3.5">{actions}</div> : null}
    </div>
  );
}

export function LoadingPanel({ children }: { children: ReactNode }) {
  return (
    <Panel>
      <p className="m-0 flex items-center gap-2 text-muted text-sm" aria-live="polite">
        <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
        {children}
      </p>
    </Panel>
  );
}

export function ErrorPanel({ title, message, action }: { title: string; message: string; action?: ReactNode }) {
  return (
    <Panel border="border-red/30" className="grid gap-2" role="alert">
      <div className="flex items-start gap-2">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-red" aria-hidden />
        <div className="text-xs leading-normal">
          <p className="m-0 text-text font-semibold">{title}</p>
          <p className="m-0 mt-1 text-muted">{message}</p>
        </div>
      </div>
      {action ? <div>{action}</div> : null}
    </Panel>
  );
}

export function InlineError({ children }: { children: ReactNode }) {
  return (
    <div role="alert" className="flex items-start gap-2 rounded border border-red/30 bg-red/5 p-3">
      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-red" aria-hidden />
      <p className="m-0 text-xs leading-normal text-text">{children}</p>
    </div>
  );
}

const RISK_STYLES: Record<string, string> = {
  prohibited: "border-red/50 bg-red/20 text-red",
  high: "border-red/30 bg-red/10 text-red",
  medium: "border-amber/30 bg-amber/10 text-amber",
  low: "border-teal/20 bg-teal/10 text-muted"
};

export function RiskBadge({ risk, label }: { risk: string; label?: string }) {
  return (
    <span className={`inline-flex items-center px-1.5 py-0.5 rounded border text-[10px] ${RISK_STYLES[risk] ?? RISK_STYLES.low}`}>
      {label ? `${label} ` : ""}
      {risk}
    </span>
  );
}

const STATUS_CLASS: Record<string, string> = {
  active: "text-green",
  completed: "text-green",
  succeeded: "text-green",
  running: "text-teal",
  queued: "text-muted",
  waiting: "text-amber",
  skipped: "text-muted",
  paused: "text-amber",
  draft: "text-muted",
  awaiting_approval: "text-amber",
  failed: "text-red",
  budget_exceeded: "text-red",
  cancelled: "text-muted",
  rejected: "text-red"
};

/** A coloured dot plus the status as the server spelled it (underscores spaced). */
export function StatusDot({ status }: { status: string }) {
  const cls = STATUS_CLASS[status.toLowerCase()] ?? "text-muted";
  return (
    <span className={`inline-flex items-center gap-1.5 text-xs whitespace-nowrap ${cls}`}>
      <span aria-hidden className="w-[7px] h-[7px] rounded-full bg-current shadow-[0_0_8px_currentColor]" />
      {status.replaceAll("_", " ")}
    </span>
  );
}

export function Stat({ label, value, tone }: { label: string; value: ReactNode; tone?: "red" | "purple" | "amber" }) {
  const toneClass =
    tone === "red" ? "text-red" : tone === "purple" ? "text-[#9b7cff]" : tone === "amber" ? "text-amber" : "text-text";
  return (
    <div className="min-w-0">
      <div className="text-faint text-[10px] uppercase tracking-[0.06em]">{label}</div>
      <div className={`mt-0.5 text-xs font-semibold wrap-anywhere ${toneClass}`}>{value}</div>
    </div>
  );
}

/** Pretty JSON behind a disclosure, so a long tool payload does not bury the trace. */
export function JsonDisclosure({ label, value, defaultOpen = false }: { label: string; value: unknown; defaultOpen?: boolean }) {
  if (value === undefined || value === null) return null;
  let text: string;
  try {
    text = typeof value === "string" ? value : JSON.stringify(value, null, 2);
  } catch {
    text = String(value);
  }
  return (
    <details className="group rounded border border-teal/[0.14] bg-[#071013]" open={defaultOpen}>
      <summary className="flex cursor-pointer select-none items-center gap-1.5 px-2.5 py-1.5 text-muted text-xs list-none [&::-webkit-details-marker]:hidden">
        <ChevronRight className="h-3 w-3 transition-transform group-open:rotate-90" aria-hidden />
        {label}
      </summary>
      <pre className="m-0 max-h-[360px] overflow-auto border-t border-teal/[0.1] p-2.5 text-[11px] text-muted whitespace-pre-wrap wrap-anywhere">
        {text}
      </pre>
    </details>
  );
}

/** `error` columns are jsonb; show a message when there is one, else the JSON. */
export function errorText(error: unknown): string | null {
  if (error === null || error === undefined || error === "") return null;
  if (typeof error === "string") return error;
  if (typeof error === "object") {
    const record = error as Record<string, unknown>;
    for (const key of ["message", "detail", "error"]) {
      if (typeof record[key] === "string" && (record[key] as string).trim()) return record[key] as string;
    }
    if (Object.keys(record).length === 0) return null;
    try {
      return JSON.stringify(error);
    } catch {
      return String(error);
    }
  }
  return String(error);
}

export function PickOneBusinessForAgents({ businessLabel, title }: { businessLabel: string; title: string }) {
  return (
    <>
      <AgentsHeader businessLabel={businessLabel} title={title} />
      <Panel className="grid min-h-[160px] place-items-center text-center text-muted">
        <p className="max-w-sm">
          Agents belong to a single business. Choose one business in the switcher above to see its agents.
        </p>
      </Panel>
    </>
  );
}
