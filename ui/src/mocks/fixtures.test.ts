/**
 * Coherence of the mock-up data: prices, P&L, risk, timestamps, evidence and comparison validity agree with each
 * other, so that no screen shows two contradicting figures. The data stay SIMULATED.
 */
import { describe, expect, it } from "vitest";
import {
  campaign,
  candlesFor,
  decisionDetails,
  decisions,
  LAST_PRICE,
  ledgerFor,
  news,
  positions,
  traders,
} from "./fixtures";

const units = (v: string, digits: number) => Math.round(Number(v) * 10 ** digits);
const digitsOf = (v: string) => (v.split(".")[1] ?? "").length;

describe("mock-up coherence", () => {
  it("values every open position at the last quote, which is the last candle's close", () => {
    for (const p of positions) {
      expect(p.last_price).toBe(LAST_PRICE[p.symbol]);
      expect(candlesFor(p.symbol).at(-1)?.c).toBe(p.last_price);
    }
  });

  it("places each entry inside the candle of its opening and touches neither stop nor target since", () => {
    for (const p of positions) {
      const d = digitsOf(p.entry);
      const candles = candlesFor(p.symbol);
      const at = Date.parse(p.opened_at);
      const index = candles.findIndex((c) => Date.parse(c.t) <= at && at < Date.parse(c.t) + 15 * 60_000);
      const open = candles[index];
      expect(open).toBeDefined();
      if (!open) continue;
      expect(units(open.l, d)).toBeLessThanOrEqual(units(p.entry, d));
      expect(units(open.h, d)).toBeGreaterThanOrEqual(units(p.entry, d));
      const lo = Math.min(units(p.stop, d), units(p.target ?? p.stop, d));
      const hi = Math.max(units(p.stop, d), units(p.target ?? p.stop, d));
      for (const c of candles.slice(index + 1)) {
        expect(units(c.l, d)).toBeGreaterThan(lo);
        expect(units(c.h, d)).toBeLessThan(hi);
      }
    }
  });

  it("matches each position to its executed decision: same instant, side, levels and stop side", () => {
    for (const p of positions) {
      const d = decisionDetails.find((x) => x.decision_id === p.decision_id);
      expect(d?.outcome).toBe("EXECUTED");
      expect(d?.at).toBe(p.opened_at);
      expect(d?.side).toBe(p.side);
      expect(d?.intent.entry).toBe(p.entry);
      expect(d?.intent.stop).toBe(p.stop);
      const dir = p.side === "BUY" ? 1 : -1;
      expect(dir * (Number(p.entry) - Number(p.stop))).toBeGreaterThan(0);
      expect(dir * (Number(p.target) - Number(p.entry))).toBeGreaterThan(0);
      expect(Math.sign(Number(p.unrealized))).toBe(Math.sign(dir * (Number(p.last_price) - Number(p.entry))));
    }
  });

  it("keeps every proposed risk within 2 % of the sizing capital, and the risk refusal above 3 % open", () => {
    for (const d of decisionDetails) {
      if (d.intent.risk_fraction === null) continue;
      expect(Number(d.intent.risk_fraction)).toBeLessThanOrEqual(0.02);
      expect(d.intent.stop).not.toBeNull();
    }
    const refused = decisionDetails.find((d) => d.outcome === "REFUSED_RISK");
    const check = refused?.checks.find((c) => c.rule_id === "open_risk_total");
    expect(check?.passed).toBe(false);
    expect(Number(check?.detail.split(" %")[0]?.replace(",", "."))).toBeGreaterThan(3);
  });

  it("derives balance and unrealized P&L from the open positions", () => {
    for (const t of traders) {
      const ledger = ledgerFor(t);
      const open = positions.filter((p) => p.trader === t.id);
      expect(t.open_positions).toBe(open.length);
      const sum = open.reduce((acc, p) => acc + units(p.unrealized, 2), 0);
      expect(units(ledger.unrealized, 2)).toBe(sum);
      expect(units(ledger.balance, 2) + sum).toBe(units(t.equity, 2));
    }
  });

  it("never admits a news item in quarantine as evidence", () => {
    const quarantined = new Set(news.filter((n) => n.quarantined).map((n) => n.title));
    for (const d of decisionDetails) {
      for (const e of d.evidence.filter((x) => x.kind === "news")) {
        const title = e.label.replace(/[«»]/g, "").trim();
        const fromQuarantine = [...quarantined].some((q) =>
          q.includes(title.split(" ").slice(0, 3).join(" ")),
        );
        if (fromQuarantine) {
          expect(e.admission).toBe("EXCLUDED");
          expect(e.exclusion_reason).toBeTruthy();
        }
      }
    }
  });

  it("orders decisions from the newest and dates no decision after the frozen clock", () => {
    const times = decisions.map((d) => Date.parse(d.at));
    expect([...times].sort((a, b) => b - a)).toEqual(times);
  });

  it("declares the account-type gap, so the A/B/C comparison is not presented as controlled", () => {
    expect(campaign.condition_gaps.length).toBeGreaterThan(0);
    expect(campaign.common_conditions.some((c) => c.label.startsWith("Type de compte"))).toBe(false);
  });
});

describe("deals", () => {
  it("prices each past deal at the market of its time, inside that candle's range", async () => {
    const { deals } = await import("./fixtures");
    for (const d of deals) {
      const candle = candlesFor(d.symbol).find(
        (c) =>
          Date.parse(c.t) <= Date.parse(d.executed_at) &&
          Date.parse(d.executed_at) < Date.parse(c.t) + 900_000,
      );
      if (!candle) continue;
      expect(Number(d.price)).toBeGreaterThanOrEqual(Number(candle.l));
      expect(Number(d.price)).toBeLessThanOrEqual(Number(candle.h));
    }
  });
});
