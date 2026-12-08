import type { ReactNode } from "react";

/** Label/value row used by the read-only record detail screens. */
export function DetailRow({ label, children }: { label: ReactNode; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[150px_minmax(0,1fr)] gap-2 py-2.5 border-b border-[rgba(117,205,197,0.1)] last:border-b-0">
      <span className="text-muted">{label}</span>
      <strong className="wrap-anywhere">{children}</strong>
    </div>
  );
}
