/** Seeded generator (mulberry32): the mock data are identical on every load and in every test. */
export function seeded(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** Integer amount in units of 10^-scale → exact decimal string with `scale` digits. */
export function fromUnits(units: number, scale = 2): string {
  const negative = units < 0;
  const abs = Math.abs(Math.round(units))
    .toString()
    .padStart(scale + 1, "0");
  const out = scale > 0 ? `${abs.slice(0, -scale)}.${abs.slice(-scale)}` : abs;
  return negative && /[1-9]/.test(out) ? `-${out}` : out;
}

/** Instant `minutes` before `baseIso` (negative: after), without milliseconds. */
export function isoMinus(baseIso: string, minutes: number): string {
  return new Date(Date.parse(baseIso) - minutes * 60_000).toISOString().replace(".000Z", "Z");
}
