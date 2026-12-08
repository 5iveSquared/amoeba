"use client";

import { type ReactNode } from "react";
import { X } from "lucide-react";

export function Drawer({
  open,
  onClose,
  title,
  subtitle,
  footer,
  children,
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  subtitle?: string;
  footer?: ReactNode;
  children: ReactNode;
}) {
  return (
    <>
      {/* Scrim */}
      <div
        className={[
          "fixed inset-0 bg-black/40 z-40 transition-opacity duration-200",
          open ? "opacity-100 pointer-events-auto" : "opacity-0 pointer-events-none",
        ].join(" ")}
        onClick={onClose}
      />

      {/* Panel */}
      <div
        className={[
          "fixed top-0 right-0 h-full w-[380px] bg-background border-l border-line z-50 flex flex-col shadow-2xl transition-transform duration-200",
          open ? "translate-x-0" : "translate-x-full",
        ].join(" ")}
      >
        {/* Header */}
        <div className="flex items-start justify-between gap-3 p-4 border-b border-line flex-shrink-0">
          <div>
            <h2 className="m-0 text-base">{title}</h2>
            {subtitle && (
              <p className="text-muted text-xs mt-0.5 leading-normal">{subtitle}</p>
            )}
          </div>
          <button
            type="button"
            onClick={onClose}
            className="inline-flex items-center justify-center gap-2 min-h-[38px] p-1.5 -m-1.5 mt-0.5 rounded border border-line text-text bg-[rgba(16,27,32,0.8)]"
            aria-label={`Close ${title} panel`}
          >
            <X size={16} />
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-4">{children}</div>

        {/* Footer */}
        {footer && (
          <div className="flex-shrink-0 p-4 border-t border-line">{footer}</div>
        )}
      </div>
    </>
  );
}
