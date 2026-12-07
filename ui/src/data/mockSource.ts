/**
 * Mock data source of milestone 4.1. Every response is tagged `SIMULATED` and `mock: true`, with the frozen
 * clock as valuation instant. It never simulates a live feed: data never change after load.
 */
import type { Sourced } from "@/domain/types";
import * as f from "@/mocks/fixtures";
import type { DataSource } from "./source";

function sourced<T>(data: T): Promise<Sourced<T>> {
  return Promise.resolve({ data, data_origin: "SIMULATED", as_of: f.MOCK_NOW, mock: true });
}

let auditCache: ReturnType<typeof f.auditEvents> | null = null;

export const mockDataSource: DataSource = {
  info: { environment: f.MOCK_ENVIRONMENT, mock: true, frozenAt: f.MOCK_NOW },
  overview: () => sourced(f.overview),
  traders: () => sourced(f.traders),
  campaign: () => sourced(f.campaign),
  positions: () => sourced(f.positions),
  deals: () => sourced(f.deals),
  ledger: (trader) => {
    const summary = f.traders.find((t) => t.id === trader) ?? f.traders[0];
    if (!summary) throw new Error("No trader in fixtures");
    return sourced(f.ledgerFor(summary));
  },
  candles: (symbol) => sourced(f.candlesFor(symbol)),
  decisions: () => sourced(f.decisions),
  decision: (id) => sourced(f.decisionDetails.find((d) => d.decision_id === id) ?? null),
  threads: () => sourced(f.threads),
  experiments: () => sourced(f.experiments),
  strategies: () => sourced(f.strategies),
  knowledge: () => sourced(f.knowledge),
  exposures: () => sourced(f.exposures),
  news: () => sourced(f.news),
  sources: () => sourced(f.sources),
  calendar: () => sourced(f.calendar),
  regimes: () => sourced(f.regimes),
  models: () => sourced(f.models),
  costs: () => sourced({ lines: f.costLines, subscriptions: f.subscriptions }),
  risk: () => sourced({ limits: f.limitUsage, incidents: f.incidents }),
  mandates: () => sourced({ active: f.mandates, drafts: f.mandateDrafts }),
  audit: () => {
    auditCache ??= f.auditEvents();
    return sourced(auditCache);
  },
  services: () => sourced(f.services),
};
