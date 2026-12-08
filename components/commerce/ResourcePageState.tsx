"use client";

import { ApiProblemError } from "@/lib/api";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";

export function ResourcePageState({
  loading,
  error,
  empty,
  children,
  retry
}: {
  loading: boolean;
  error: unknown;
  empty: boolean;
  children: React.ReactNode;
  retry?: () => void;
}) {
  if (loading) return <Panel className="grid min-h-[220px] place-items-center text-muted" aria-live="polite">Loading records…</Panel>;
  if (error) {
    const detail = error instanceof ApiProblemError ? error.detail : "The server may be temporarily unavailable.";
    return (
      <Panel role="alert">
        <strong>We couldn’t load these records.</strong>
        <p className="text-muted leading-normal">{detail}</p>
        {retry ? <Button variant="primary" type="button" onClick={retry}>Retry</Button> : null}
      </Panel>
    );
  }
  if (empty) return <Panel><p className="text-muted leading-normal">No records were returned for this scope.</p></Panel>;
  return <>{children}</>;
}
