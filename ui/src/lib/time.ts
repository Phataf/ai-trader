/** Display helpers for UTC instants. Business times stay UTC; the local time is offered as a secondary reading. */
export type IsoInstant = string;

const cache = new Map<string, Intl.DateTimeFormat>();

function dtf(locale: string, options: Intl.DateTimeFormatOptions): Intl.DateTimeFormat {
  const key = `${locale}|${JSON.stringify(options)}`;
  let formatter = cache.get(key);
  if (!formatter) {
    formatter = new Intl.DateTimeFormat(locale, options);
    cache.set(key, formatter);
  }
  return formatter;
}

export function formatUtc(iso: IsoInstant, locale: string, { seconds = false, date = true } = {}): string {
  const options: Intl.DateTimeFormatOptions = {
    timeZone: "UTC",
    hour: "2-digit",
    minute: "2-digit",
    ...(seconds ? { second: "2-digit" } : {}),
    ...(date ? { day: "2-digit", month: "2-digit" } : {}),
  };
  return dtf(locale, options).format(new Date(iso));
}

export function formatDay(iso: IsoInstant, locale: string): string {
  return dtf(locale, { timeZone: "UTC", day: "2-digit", month: "short", year: "numeric" }).format(
    new Date(iso),
  );
}

export function formatLocal(iso: IsoInstant, locale: string): string {
  return dtf(locale, { dateStyle: "medium", timeStyle: "medium" }).format(new Date(iso));
}

/** Elapsed time between two instants, e.g. "12 min", "3 h 05", "2 j". */
export function formatElapsed(from: IsoInstant, to: IsoInstant): string {
  const minutes = Math.max(0, Math.round((Date.parse(to) - Date.parse(from)) / 60_000));
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  if (hours < 48) return `${hours} h ${String(minutes % 60).padStart(2, "0")}`;
  return `${Math.floor(hours / 24)} j`;
}
