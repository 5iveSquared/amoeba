"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { AlertTriangle, CheckCircle2, Clock, Copy, Lock } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";
import { useApiClient } from "@/components/ApiClientProvider";

export type SchedulerStatusState = {
  configured: boolean;
  scan_path: string;
};

/**
 * Generate a token in the browser, using the platform CSPRNG.
 *
 * Deliberately not asked of the server. A token minted server-side would pass
 * through a response body, and quite possibly a log line or an error report, on
 * its way to a person who is only going to paste it into their own environment.
 * Generating it here means the only copies are this page and wherever the
 * operator puts it.
 */
function generateToken(): string {
  const bytes = new Uint8Array(32);
  crypto.getRandomValues(bytes);
  // URL-safe base64 without padding: 43 characters, comfortably over the
  // 32-character minimum production enforces, and safe in a shell or YAML.
  return btoa(String.fromCharCode(...bytes))
    .replace(/\+/g, "-")
    .replace(/\//g, "_")
    .replace(/=+$/, "");
}

function CopyLine({ label, value }: { label: string; value: string }) {
  const [copied, setCopied] = useState(false);
  // The "Copied" flag resets on a timer, and this panel can be unmounted while
  // that timer is still pending — navigating away right after copying. Holding
  // the handle so it can be cleared keeps the callback from firing into a
  // component that no longer exists.
  const resetTimer = useRef<number | undefined>(undefined);

  useEffect(() => () => window.clearTimeout(resetTimer.current), []);

  return (
    <div className="grid gap-1">
      <div className="flex items-center justify-between gap-2">
        <span className="text-faint text-[11px] uppercase tracking-[0.06em]">{label}</span>
        <button
          type="button"
          onClick={() => {
            void navigator.clipboard?.writeText(value);
            setCopied(true);
            window.clearTimeout(resetTimer.current);
            resetTimer.current = window.setTimeout(() => setCopied(false), 1500);
          }}
          className="inline-flex items-center gap-1 text-teal text-[11px] hover:underline"
        >
          <Copy className="h-3 w-3" aria-hidden />
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
      <pre className="m-0 overflow-x-auto rounded border border-teal/[0.14] bg-[#071013] p-2.5 text-muted text-xs">
        {value}
      </pre>
    </div>
  );
}

/**
 * Setting up scheduled Gmail sync.
 *
 * The scheduler secret belongs to the deployment rather than to a business, so
 * it lives in the environment like every other operator setting — this screen
 * exists to stop that being knowledge you have to already have. It mints a
 * token and shows exactly where to put it; it deliberately does not store one.
 */
export function SchedulerSetup({ apiBaseUrl }: { apiBaseUrl?: string }) {
  const client = useApiClient();
  const [status, setStatus] = useState<SchedulerStatusState | null>(null);
  const [loading, setLoading] = useState(true);
  const [token, setToken] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const response = await client.get<SchedulerStatusState>(
        "/v1/connectors/gmail/scheduler"
      );
      setStatus(response.data);
    } catch {
      setStatus(null);
    } finally {
      setLoading(false);
    }
  }, [client]);

  useEffect(() => {
    void load();
  }, [load]);

  if (loading) {
    return (
      <Panel>
        <p className="m-0 text-muted text-sm">Checking scheduled sync…</p>
      </Panel>
    );
  }

  const host = apiBaseUrl?.replace(/\/$/, "") ?? "<your Amoeba API URL>";
  const scanUrl = `${host}${status?.scan_path ?? "/v1/connectors/gmail/scan-all"}`;

  return (
    <Panel className="grid gap-3">
      <div className="flex items-start gap-2.5">
        <span className="grid place-items-center w-7 h-7 rounded-[6px] bg-[#1a3040] text-sm">
          <Clock className="h-3.5 w-3.5 text-teal" aria-hidden />
        </span>
        <div>
          <strong className="text-sm">Scheduled inbox sync</strong>
          <p className="m-0 mt-0.5 text-muted text-xs">
            {status?.configured
              ? "This deployment can authenticate its own scheduled jobs."
              : "Not configured — the inbox only fills when someone syncs it by hand."}
          </p>
        </div>
      </div>

      {status?.configured ? (
        <div className="flex items-start gap-2 rounded border border-green/30 bg-green/5 p-3">
          <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-green" aria-hidden />
          <div className="text-xs leading-normal">
            <p className="m-0 text-text">A scheduler token is set.</p>
            <p className="m-0 mt-1 text-muted">
              Point a scheduler at the endpoint below every 15 minutes or so. Each run costs
              one Gmail request when nothing new has arrived, because every mailbox resumes
              from where the last sync finished.
            </p>
          </div>
        </div>
      ) : (
        <div className="flex items-start gap-2 rounded border border-amber/30 bg-amber/5 p-3">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber" aria-hidden />
          <div className="text-xs leading-normal">
            <p className="m-0 text-text">No scheduler token is set.</p>
            <p className="m-0 mt-1 text-muted">
              The scheduled endpoints refuse to run without one, rather than accepting an
              empty secret. Generate a token below, put it in this deployment&apos;s
              environment, and restart the API.
            </p>
          </div>
        </div>
      )}

      {token ? (
        <div className="grid gap-3 rounded border border-teal/[0.16] bg-[#0d2029] p-3">
          <p className="m-0 text-xs text-text">
            Shown once. It is generated in your browser and never sent to the server, so
            this page is the only copy until you save it somewhere.
          </p>
          <CopyLine label="1 — add to the environment, then restart" value={`AMOEBA_GOOGLE_SCHEDULER_TOKEN=${token}`} />
          <CopyLine
            label="2 — run this on a schedule"
            value={`curl -fsS -X POST -H "Authorization: Bearer ${token}" \\\n  ${scanUrl}`}
          />
          <p className="m-0 flex items-start gap-1.5 text-faint text-[11px] leading-normal">
            <Lock className="mt-px h-3 w-3 shrink-0" aria-hidden />
            Replacing an existing token stops any scheduler still presenting the old one,
            from the moment the API restarts.
          </p>
        </div>
      ) : (
        <div className="flex flex-wrap items-center gap-2">
          <Button type="button" onClick={() => setToken(generateToken())}>
            {status?.configured ? "Generate a replacement token" : "Generate a token"}
          </Button>
          {status?.configured ? (
            <span className="text-muted text-xs">
              Only if you are rotating it — the current one keeps working until you change it.
            </span>
          ) : null}
        </div>
      )}
    </Panel>
  );
}
