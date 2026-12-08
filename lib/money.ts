/**
 * Decimal arithmetic on money, without floats.
 *
 * Every money column in the schema is `numeric(20,6)` and the API sends and
 * receives those figures as strings ("319.990000"). `Number("0.07") * 3` is
 * `0.21000000000000002`, so a running total built with `parseFloat` disagrees
 * with the server about the invoice the user is looking at. These helpers work
 * on the digits: parse to a scaled `bigint`, compute exactly, and quantize once
 * at the end with the same half-up rounding `services/calculations.py` uses.
 *
 * A figure that is not a decimal number comes back as `null` rather than `0`.
 * A half-typed "1." is not the same as nothing, and a total that quietly
 * treated it as zero would be a number nobody computed.
 */

/** The schema's money scale: `numeric(20,6)`. */
export const MONEY_SCALE = 6;

/** No exponent form, no thousands separators — what an `<input>` yields. */
const DECIMAL = /^-?\d+(?:\.\d+)?$/;

type Scaled = { units: bigint; scale: number };

// `tsconfig.json` targets ES2017, where BigInt *literals* (`10n`) are a syntax
// error. The `BigInt()` constructor is fine, so the constants are built once.
const ZERO = BigInt(0);
const ONE = BigInt(1);
const TWO = BigInt(2);
const TEN = BigInt(10);

function parse(raw: string): Scaled | null {
  const value = raw.trim();
  if (!DECIMAL.test(value)) return null;
  const negative = value.startsWith("-");
  const [whole, fraction = ""] = (negative ? value.slice(1) : value).split(".");
  const units = BigInt(`${whole}${fraction}`);
  return { units: negative ? -units : units, scale: fraction.length };
}

/** Rescale with ROUND_HALF_UP away from zero, matching the server. */
function rescale({ units, scale }: Scaled, target: number): bigint {
  if (scale === target) return units;
  if (scale < target) return units * TEN ** BigInt(target - scale);
  const divisor = TEN ** BigInt(scale - target);
  const negative = units < ZERO;
  const magnitude = negative ? -units : units;
  const quotient = magnitude / divisor;
  const rounded = (magnitude % divisor) * TWO >= divisor ? quotient + ONE : quotient;
  return negative ? -rounded : rounded;
}

function render(units: bigint, scale: number): string {
  const negative = units < ZERO;
  const digits = (negative ? -units : units).toString().padStart(scale + 1, "0");
  const whole = digits.slice(0, digits.length - scale);
  const fraction = scale === 0 ? "" : `.${digits.slice(digits.length - scale)}`;
  return `${negative ? "-" : ""}${whole}${fraction}`;
}

/** Whether this string is a decimal number the server would accept. */
export function isDecimal(value: string): boolean {
  return parse(value) !== null;
}

/** `value` at the schema's scale, or `null` when it is not a decimal number. */
export function toMoney(value: string): string | null {
  const parsed = parse(value);
  return parsed === null ? null : render(rescale(parsed, MONEY_SCALE), MONEY_SCALE);
}

/** `a × b` at the schema's scale, or `null` when either side is not a number. */
export function multiplyMoney(a: string, b: string): string | null {
  const left = parse(a);
  const right = parse(b);
  if (left === null || right === null) return null;
  return render(
    rescale(
      { units: left.units * right.units, scale: left.scale + right.scale },
      MONEY_SCALE
    ),
    MONEY_SCALE
  );
}

/** The sum of every value, or `null` when any one of them is not a number. */
export function sumMoney(values: string[]): string | null {
  let total = ZERO;
  for (const value of values) {
    const parsed = parse(value);
    if (parsed === null) return null;
    total += rescale(parsed, MONEY_SCALE);
  }
  return render(total, MONEY_SCALE);
}

/**
 * A decimal string as currency, formatted from the digits.
 *
 * `Intl.NumberFormat` accepts a string and formats it without ever becoming a
 * double, which is why the amount is not converted first. Its TypeScript
 * signature predates that, hence the cast.
 */
export function formatMoney(amount: string, currency: string): string {
  const value = toMoney(amount);
  if (value === null) return "—";
  const formatter = new Intl.NumberFormat("en-US", {
    style: "currency",
    currency
  }) as unknown as { format(input: string): string };
  return formatter.format(value);
}
