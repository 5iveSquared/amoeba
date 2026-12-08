import type { ReactNode } from "react";
import { AlertTriangle } from "lucide-react";

/**
 * The "something needs your attention" banner.
 *
 * Amber, `role="alert"`, and never a replacement for the view it sits above:
 * whatever controls the user needs in order to act on it stay reachable. Four
 * places now say this — an expired Gmail grant on two tabs, and a connection
 * status that could not be read on the same two — so the shape lives here
 * rather than being retyped with slightly different padding each time.
 */
export function Notice({
  title,
  children,
  action,
}: {
  title: string;
  children: ReactNode;
  /** Usually a `NoticeAction`. Omitted when there is nothing for the user to do. */
  action?: ReactNode;
}) {
  return (
    <div role="alert" className="rounded-lg bg-amber/10 border border-amber/30 p-3 space-y-2">
      <div className="flex items-center gap-2 text-xs text-amber">
        <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
        <span className="font-semibold">{title}</span>
      </div>
      <p className="text-xs text-muted">{children}</p>
      {action}
    </div>
  );
}

/** The button that belongs inside a `Notice`. */
export function NoticeAction({
  onClick,
  disabled,
  children,
}: {
  onClick: () => void;
  disabled?: boolean;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs bg-amber/20 text-amber hover:bg-amber/30 transition-colors disabled:opacity-50"
    >
      {children}
    </button>
  );
}
