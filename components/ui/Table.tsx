import type { ComponentPropsWithRef } from "react";
import { cx } from "@/components/ui/cx";

/**
 * Cell classes. Padding and text alignment are dropped from the base when the
 * caller supplies their own, because two utilities for the same property have
 * no defined precedence in the generated stylesheet.
 */
function cell(extra: string, className?: string) {
  const given = className ?? "";
  const overrides = (pattern: RegExp) => pattern.test(given);
  return cx(
    overrides(/(^|\s)p-\[/) ? null : "p-[11px_10px]",
    "border-b border-[rgba(117,205,197,0.11)]",
    overrides(/(^|\s)text-(left|center|right|justify)(\s|$)/) ? null : "text-left",
    "align-middle",
    extra,
    className
  );
}

export function Table({ className, ...props }: ComponentPropsWithRef<"table">) {
  return <table className={cx("w-full border-collapse", className)} {...props} />;
}

export function Th({ className, ...props }: ComponentPropsWithRef<"th">) {
  return <th className={cell("text-muted text-xs font-[650]", className)} {...props} />;
}

export function Td({ className, ...props }: ComponentPropsWithRef<"td">) {
  return <td className={cell("", className)} {...props} />;
}
