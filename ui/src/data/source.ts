/**
 * Read-only data port of the interface. Milestone 4.1 plugs the mock implementation; milestone 4.2 plugs the
 * generated client of the read API (`127.0.0.1`, role `tia_ui`). There is deliberately no write method: the
 * interface passes no order, changes no limit and stores no secret. Sensitive actions of milestone 4.7 will go
 * through the operations API with re-authentication, never through this port.
 */
import type {
  AuditEvent,
  CalendarItem,
  Campaign,
  Candle,
  ChatThread,
  CostLine,
  DealRow,
  DecisionDetail,
  DecisionSummary,
  Environment,
  ExperimentView,
  ExposureView,
  IncidentView,
  KnowledgeView,
  LedgerView,
  LimitUsage,
  MandateDraft,
  MandateView,
  ModelView,
  NewsItem,
  Overview,
  Position,
  RegimeView,
  ServiceStatus,
  Sourced,
  SourceView,
  StrategyView,
  SubscriptionView,
  TraderId,
  TraderSummary,
} from "@/domain/types";

export interface DataSourceInfo {
  environment: Environment;
  mock: boolean;
  /** Frozen clock of the mock-ups; null once real data flow. */
  frozenAt: string | null;
}

export interface DataSource {
  info: DataSourceInfo;
  overview(): Promise<Sourced<Overview>>;
  traders(): Promise<Sourced<TraderSummary[]>>;
  campaign(): Promise<Sourced<Campaign>>;
  positions(): Promise<Sourced<Position[]>>;
  deals(): Promise<Sourced<DealRow[]>>;
  ledger(trader: TraderId): Promise<Sourced<LedgerView>>;
  candles(symbol: string): Promise<Sourced<Candle[]>>;
  decisions(): Promise<Sourced<DecisionSummary[]>>;
  decision(id: string): Promise<Sourced<DecisionDetail | null>>;
  threads(): Promise<Sourced<ChatThread[]>>;
  experiments(): Promise<Sourced<ExperimentView[]>>;
  strategies(): Promise<Sourced<StrategyView[]>>;
  knowledge(): Promise<Sourced<KnowledgeView[]>>;
  exposures(): Promise<Sourced<ExposureView[]>>;
  news(): Promise<Sourced<NewsItem[]>>;
  sources(): Promise<Sourced<SourceView[]>>;
  calendar(): Promise<Sourced<CalendarItem[]>>;
  regimes(): Promise<Sourced<RegimeView[]>>;
  models(): Promise<Sourced<ModelView[]>>;
  costs(): Promise<Sourced<{ lines: CostLine[]; subscriptions: SubscriptionView[] }>>;
  risk(): Promise<Sourced<{ limits: LimitUsage[]; incidents: IncidentView[] }>>;
  mandates(): Promise<Sourced<{ active: MandateView[]; drafts: MandateDraft[] }>>;
  audit(): Promise<Sourced<AuditEvent[]>>;
  services(): Promise<Sourced<ServiceStatus[]>>;
}
