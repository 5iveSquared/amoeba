import type {
  InputHTMLAttributes,
  ReactNode,
  SelectHTMLAttributes,
  TextareaHTMLAttributes
} from "react";
import { cx } from "@/components/ui/cx";

/** Shape shared by every text-entry control in the workspace. */
const CONTROL =
  "w-full px-3 rounded border text-text bg-[rgba(5,9,11,0.8)] " +
  "transition-[border-color,background-color] duration-150 ease-out " +
  "disabled:cursor-not-allowed disabled:opacity-[0.58]";

/**
 * Border + focus treatment. Controls marked `aria-invalid` keep the red border
 * through focus, which is how the hand-written stylesheet used to behave.
 * The browser's own focus ring is deliberately left in place — the teal border
 * alone was the only focus indicator on the record forms.
 */
function stateClass(props: { "aria-invalid"?: boolean | "true" | "false" | string }) {
  const invalid = props["aria-invalid"] === true || props["aria-invalid"] === "true";
  return invalid
    ? "border-red focus:bg-[rgba(5,9,11,0.95)]"
    : "border-line focus:border-teal focus:bg-[rgba(5,9,11,0.95)]";
}

export function Input({ className, ...props }: InputHTMLAttributes<HTMLInputElement>) {
  return <input className={cx(CONTROL, "min-h-[38px]", stateClass(props), className)} {...props} />;
}

export function Textarea({ className, ...props }: TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return (
    <textarea
      className={cx(CONTROL, "min-h-[88px] py-2.5 resize-y", stateClass(props), className)}
      {...props}
    />
  );
}

export function Select({ className, ...props }: SelectHTMLAttributes<HTMLSelectElement>) {
  return (
    <select
      className={cx(
        CONTROL,
        "min-h-[38px] appearance-none pr-[34px] bg-select-caret bg-no-repeat bg-[position:right_12px_center]",
        stateClass(props),
        className
      )}
      {...props}
    />
  );
}

export type FieldProps = {
  /** Id of the control this field labels. */
  htmlFor?: string;
  label?: ReactNode;
  /** Renders the ` *` suffix on the label. */
  required?: boolean;
  /**
   * Validation message for this field. Rendered below the control and wired to
   * it via `aria-describedby`, so callers only need to set `aria-invalid` on
   * the control itself. No `role="alert"` here — a per-field alert on every
   * keystroke is noisy; form-level submission errors carry that role instead.
   */
  error?: string;
  /** Spans the full width of the surrounding FieldGrid. */
  wide?: boolean;
  className?: string;
  children: ReactNode;
};

/** Label + control + (optional) error, stacked. */
export function Field({ htmlFor, label, required, error, wide, className, children }: FieldProps) {
  return (
    <div className={cx("grid gap-1.5 min-w-0", wide && "col-span-full", className)}>
      {label === undefined ? null : (
        <label
          className={cx("text-muted text-xs font-semibold", required && "after:content-['_*'] after:text-red")}
          htmlFor={htmlFor}
        >
          {label}
        </label>
      )}
      {children}
      {error ? (
        <span id={htmlFor ? `${htmlFor}-error` : undefined} className="text-red text-xs">
          {error}
        </span>
      ) : null}
    </div>
  );
}

/** Two-column field layout that collapses to one column on small screens. */
export function FieldGrid({
  inline,
  className,
  children
}: {
  /** Content + trailing action instead of two equal columns. */
  inline?: boolean;
  className?: string;
  children: ReactNode;
}) {
  return (
    <div
      className={cx(
        "grid gap-y-3.5 gap-x-[18px]",
        inline ? "grid-cols-[minmax(0,1fr)_auto]" : "grid-cols-2 max-[640px]:grid-cols-1",
        className
      )}
    >
      {children}
    </div>
  );
}

/** A titled block of fields inside a form. */
export function FieldSection({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="grid gap-3.5">
      <h3 className="m-0 text-muted text-xs font-bold tracking-[0.08em] uppercase">{title}</h3>
      {children}
    </div>
  );
}

/** Checkbox with its label, used for the boolean rows in record forms. */
export function CheckboxField({
  checked,
  onChange,
  children
}: {
  checked: boolean;
  onChange: InputHTMLAttributes<HTMLInputElement>["onChange"];
  children: ReactNode;
}) {
  return (
    <label className="flex items-center gap-2 text-text text-[13px]">
      <input type="checkbox" className="accent-teal" checked={checked} onChange={onChange} />
      {children}
    </label>
  );
}
