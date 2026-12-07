import type { ReactNode } from "react";
import { useI18n } from "@/i18n";
import {
  type DecimalString,
  formatAmount,
  formatExact,
  formatPercent,
  isDecimalString,
  signOf,
} from "@/lib/decimal";
import { formatUtc, type IsoInstant } from "@/lib/time";

function tone(value: DecimalString, colored: boolean): string {
  if (!colored) return "num";
  const sign = signOf(value);
  return sign > 0 ? "num pos" : sign < 0 ? "num neg" : "num";
}

interface AmountProps {
  value: DecimalString | null;
  digits?: number;
  /** Results are signed and colored; levels (balances, prices) are not. */
  signed?: boolean;
  unit?: string;
  className?: string;
}

export function Amount({ value, digits = 2, signed = false, unit, className = "" }: AmountProps) {
  const { locale } = useI18n();
  if (value === null) return <span className={`num faint ${className}`}>—</span>;
  return (
    <span className={`${tone(value, signed)} ${className}`}>
      {formatAmount(value, { digits, signed, locale })}
      {unit ? <span className="unit"> {unit}</span> : null}
    </span>
  );
}

export function Percent({
  value,
  digits = 1,
  signed = false,
  className = "",
}: {
  value: DecimalString | null;
  digits?: number;
  signed?: boolean;
  className?: string;
}) {
  const { locale } = useI18n();
  if (value === null) return <span className={`num faint ${className}`}>—</span>;
  return (
    <span className={`${tone(value, signed)} ${className}`}>
      {formatPercent(value, { digits, signed, locale })}
    </span>
  );
}

/** Price or volume with every digit the source carries. */
export function Exact({ value, className = "" }: { value: DecimalString | null; className?: string }) {
  const { locale } = useI18n();
  if (value === null) return <span className={`num faint ${className}`}>—</span>;
  return <span className={`num ${className}`}>{formatExact(value, locale)}</span>;
}

export function Time({
  at,
  seconds = false,
  date = true,
}: {
  at: IsoInstant;
  seconds?: boolean;
  date?: boolean;
}) {
  const { locale } = useI18n();
  return (
    <time className="num" dateTime={at} title={`${at} (UTC)`}>
      {formatUtc(at, locale, { seconds, date })}
    </time>
  );
}

/** Free-text evidence value: printed with every digit when it is a bare decimal, as written otherwise. */
export function EvidenceValue({ value, className = "" }: { value: string; className?: string }) {
  return isDecimalString(value) ? (
    <Exact value={value} className={className} />
  ) : (
    <span className={className}>{value}</span>
  );
}

export function Unit({ children }: { children: ReactNode }) {
  return <span className="unit">{children}</span>;
}
