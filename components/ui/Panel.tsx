import type { HTMLAttributes } from "react";
import { cx } from "@/components/ui/cx";

export type PanelProps = HTMLAttributes<HTMLElement> & {
  /** Rendered element. Defaults to `section`. */
  as?: "section" | "div" | "aside" | "article" | "form";
  /**
   * Border colour utility. Kept out of `className` because two competing
   * `border-*` utilities have no defined precedence.
   */
  border?: string;
};

/** The bordered, shadowed surface every workspace screen is built from. */
export function Panel({ as: Tag = "section", border = "border-line", className, ...props }: PanelProps) {
  return (
    <Tag
      className={cx(
        "p-4 border rounded bg-[rgba(12,20,24,0.9)] shadow-panel has-[table]:overflow-x-auto",
        border,
        className
      )}
      {...props}
    />
  );
}
