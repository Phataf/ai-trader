/**
 * Operational data source of milestone 4.2. Only the health slice (services, integrity, accounts) has a real
 * source, read by `src/api/hooks.ts`. Every other view rejects with `NoOperationalSourceError`, displayed as
 * « non disponible » — never as fixtures, never as zeros.
 */
import type { DataSource } from "./source";

export class NoOperationalSourceError extends Error {
  constructor() {
    super("no_operational_source");
    this.name = "NoOperationalSourceError";
  }
}

const unavailable = () => Promise.reject(new NoOperationalSourceError());

export const operationalDataSource: DataSource = {
  info: { environment: "UNKNOWN", mock: false, frozenAt: null },
  overview: unavailable,
  traders: unavailable,
  campaign: unavailable,
  positions: unavailable,
  deals: unavailable,
  ledger: unavailable,
  candles: unavailable,
  decisions: unavailable,
  decision: unavailable,
  threads: unavailable,
  experiments: unavailable,
  strategies: unavailable,
  knowledge: unavailable,
  exposures: unavailable,
  news: unavailable,
  sources: unavailable,
  calendar: unavailable,
  regimes: unavailable,
  models: unavailable,
  costs: unavailable,
  risk: unavailable,
  mandates: unavailable,
  audit: unavailable,
  services: unavailable,
};
