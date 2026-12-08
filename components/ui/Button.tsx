import type { ComponentPropsWithRef } from "react";
import { cx } from "@/components/ui/cx";

const variantClass = {
  primary: "border-transparent text-[#031312] bg-teal",
  ghost: "border-line text-text bg-[rgba(16,27,32,0.8)]",
  danger: "border-red/[0.38] text-[#ffe9e8] bg-red/[0.12]"
} as const;

export type ButtonVariant = keyof typeof variantClass;

export type ButtonProps = ComponentPropsWithRef<"button"> & { variant?: ButtonVariant };

/**
 * The workspace action button. `variant` picks the fill; anything else
 * (sizing, spacing, text overrides) comes in through `className`.
 */
export function Button({ variant = "primary", className, ...props }: ButtonProps) {
  return (
    <button
      className={cx(
        "inline-flex items-center justify-center gap-2 min-h-[38px] px-[13px] rounded border",
        variantClass[variant],
        className
      )}
      {...props}
    />
  );
}
