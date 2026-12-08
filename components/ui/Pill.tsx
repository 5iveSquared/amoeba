import type { HTMLAttributes } from "react";
import { cx } from "@/components/ui/cx";

/** Small neutral metadata chip. */
export function Pill({ className, ...props }: HTMLAttributes<HTMLSpanElement>) {
  return (
    <span
      className={cx(
        "inline-flex items-center min-h-6 px-2 rounded-full border border-[rgba(117,205,197,0.15)] text-[#bbccce] text-xs bg-white/[0.04]",
        className
      )}
      {...props}
    />
  );
}
