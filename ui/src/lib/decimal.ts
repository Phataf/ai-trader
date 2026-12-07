/**
 * Exact decimal handling for display. Amounts, prices and volumes travel as decimal strings (contracts use
 * `Decimal`); they are never converted to binary floating point for display. `Intl.NumberFormat` formats a
 * numeric string exactly (ECMA-402, Intl.NumberFormat v3).
 * Numbers derived from decimals (`toNumberForGeometry`) only size bars and place chart points; they are never
 * shown as figures.
 */
export type DecimalString = string;

const DECIMAL_RE = /^-?\d+(\.\d+)?$/;

export function isDecimalString(value: string): boolean {
  return DECIMAL_RE.test(value);
}

function assertDecimal(value: string): void {
  if (!DECIMAL_RE.test(value)) throw new TypeError(`Not a decimal string: ${value}`);
}

/** -1, 0 or 1, read from the string without conversion. */
export function signOf(value: DecimalString): -1 | 0 | 1 {
  assertDecimal(value);
  if (/^-?0+(\.0+)?$/.test(value)) return 0;
  return value.startsWith("-") ? -1 : 1;
}

function split(value: DecimalString): { negative: boolean; digits: bigint; scale: number } {
  assertDecimal(value);
  const negative = value.startsWith("-");
  const body = negative ? value.slice(1) : value;
  const [intPart = "0", fracPart = ""] = body.split(".");
  return { negative, digits: BigInt(intPart + fracPart), scale: fracPart.length };
}

function toScaled(value: DecimalString, scale: number): bigint {
  const { negative, digits, scale: own } = split(value);
  const scaled = digits * 10n ** BigInt(scale - own);
  return negative ? -scaled : scaled;
}

function fromScaled(scaled: bigint, scale: number): DecimalString {
  const negative = scaled < 0n;
  const abs = (negative ? -scaled : scaled).toString().padStart(scale + 1, "0");
  const intPart = abs.slice(0, abs.length - scale);
  const fracPart = scale > 0 ? `.${abs.slice(abs.length - scale)}` : "";
  const out = `${intPart}${fracPart}`;
  return negative && /[1-9]/.test(out) ? `-${out}` : out;
}

function commonScale(values: DecimalString[]): number {
  return Math.max(0, ...values.map((v) => split(v).scale));
}

export function compareDecimal(a: DecimalString, b: DecimalString): number {
  const scale = commonScale([a, b]);
  const diff = toScaled(a, scale) - toScaled(b, scale);
  return diff === 0n ? 0 : diff < 0n ? -1 : 1;
}

export function addDecimal(...values: DecimalString[]): DecimalString {
  const scale = commonScale(values);
  return fromScaled(
    values.reduce((sum, v) => sum + toScaled(v, scale), 0n),
    scale,
  );
}

export function subtractDecimal(a: DecimalString, b: DecimalString): DecimalString {
  const scale = commonScale([a, b]);
  return fromScaled(toScaled(a, scale) - toScaled(b, scale), scale);
}

/** For geometry only (bar widths, chart coordinates): never for a displayed figure. */
export function toNumberForGeometry(value: DecimalString): number {
  assertDecimal(value);
  return Number(value);
}

const MINUS = "−";

export interface AmountOptions {
  digits?: number;
  /** Always show + or − (default true for results, false for levels such as prices). */
  signed?: boolean;
  locale: string;
}

function format(value: DecimalString, options: Intl.NumberFormatOptions, locale: string): string {
  assertDecimal(value);
  const formatter = new Intl.NumberFormat(locale, { roundingMode: "halfExpand", ...options });
  return formatter
    .format(value as Intl.StringNumericLiteral)
    .replace(/^-/, MINUS)
    .replace("-", MINUS);
}

export function formatAmount(
  value: DecimalString,
  { digits = 2, signed = false, locale }: AmountOptions,
): string {
  return format(
    value,
    {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
      signDisplay: signed ? "exceptZero" : "auto",
    },
    locale,
  );
}

/** `value` is a fraction ("0.1234" = 12,34 %). */
export function formatPercent(
  value: DecimalString,
  { digits = 1, signed = false, locale }: AmountOptions,
): string {
  return format(
    value,
    {
      style: "percent",
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
      signDisplay: signed ? "exceptZero" : "auto",
    },
    locale,
  );
}

/** Keeps every digit the source carries (prices, volumes): no rounding. */
export function formatExact(value: DecimalString, locale: string): string {
  const { scale } = split(value);
  return format(value, { minimumFractionDigits: scale, maximumFractionDigits: Math.min(scale, 20) }, locale);
}
