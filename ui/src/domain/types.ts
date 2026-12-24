/**
 * View models of the supervision screens. Where a frozen contract exists, its generated type is used
 * (`src/contracts/generated.ts`). The other shapes are provisional: the read contracts of milestone 4.2
 * (`src/traderia/api/schemas/`) will replace them, and the mock data source will then be swapped for the API
 * client without touching the screens.
 */
import type {
  Approach,
  AuditEvent,
  DataOrigin,
  KillSwitchLevel,
  Severity,
  Side,
  StrategyHorizon,
  ValidationStatus,
} from "@/contracts/generated";
import type { DecimalString } from "@/lib/decimal";
import type { IsoInstant } from "@/lib/time";

export type {
  Approach,
  AuditEvent,
  DataOrigin,
  KillSwitchLevel,
  Severity,
  Side,
  StrategyHorizon,
  ValidationStatus,
};

/** `UNKNOWN`: operational mode before (or without) a successful read of the database type. */
export type Environment = "SIMULATION" | "DEMO" | "REAL" | "UNKNOWN";
export type TraderId = "trader-a" | "trader-b" | "trader-c";

/** Every response of the data source carries its provenance and its valuation instant. */
export interface Sourced<T> {
  data: T;
  data_origin: DataOrigin;
  as_of: IsoInstant;
  /** True for the mock data source of milestone 4.1. */
  mock: boolean;
}

export interface SeriesPoint {
  t: IsoInstant;
  v: DecimalString;
}

export type ServiceState = "ok" | "degraded" | "down" | "pending";

export interface ServiceStatus {
  id: string;
  name: string;
  state: ServiceState;
  detail: string;
  since: IsoInstant;
  version?: string;
  milestone?: string;
}

export interface TraderSummary {
  id: TraderId;
  label: string;
  letter: "A" | "B" | "C";
  approach: Approach;
  account_ref: string;
  mandate_id: string;
  mandate_version: number;
  capital_reference: DecimalString;
  equity: DecimalString;
  trading_result: DecimalString;
  result_fraction: DecimalString;
  direct_costs: DecimalString;
  max_drawdown_fraction: DecimalString;
  loss_budget_total: DecimalString;
  loss_budget_consumed: DecimalString;
  open_positions: number;
  trades: number;
  wins: number;
  mean_r: DecimalString;
  state: "ACTIVE" | "PAUSED";
  equity_series: SeriesPoint[];
}

export interface AlertItem {
  alert_id: string;
  severity: Severity;
  code: string;
  message: string;
  raised_at: IsoInstant;
  source: string;
  account_ref?: string;
}

export interface MarketSession {
  name: string;
  opens_utc: string;
  closes_utc: string;
  open: boolean;
}

/**
 * The emergency stop as read: its level is known only when the state is `AVAILABLE`. An empty or unread state
 * (`NOT_DEPLOYED`, `UNKNOWN`, `UNAVAILABLE`, `STALE`) is named as such and is never shown as « inactive ».
 */
export type KillSwitchState =
  | { availability: "AVAILABLE"; level: KillSwitchLevel }
  | { availability: "NOT_DEPLOYED" | "UNKNOWN" | "UNAVAILABLE" | "STALE"; level: KillSwitchLevel | null };

export interface Overview {
  services: ServiceStatus[];
  integrity: {
    last_verify_at: IsoInstant;
    verify_ok: boolean;
    checkpoint_at: IsoInstant;
    checkpoint_ok: boolean;
  };
  kill_switch: KillSwitchState;
  traders: TraderSummary[];
  alerts: AlertItem[];
  recent_decisions: DecisionSummary[];
  costs_month: {
    ai: DecimalString;
    data: DecimalString;
    infra: DecimalString;
    total: DecimalString;
    budget: DecimalString;
  };
  sessions: MarketSession[];
}

/** ``skipped``: never reached. ``unknown``: nothing establishes what happened at this station. */
export type StationState =
  | "passed"
  | "reduced"
  | "refused"
  | "pending"
  | "skipped"
  | "not_executed"
  | "uncertain"
  | "unknown";
export type ChainStation = "intent" | "risk" | "compliance" | "command" | "execution";

export interface ControlChain {
  intent: StationState;
  risk: StationState;
  compliance: StationState;
  command: StationState;
  execution: StationState;
}

export type DecisionOutcome = "EXECUTED" | "REFUSED_RISK" | "REFUSED_COMPLIANCE" | "NO_TRADE" | "UNKNOWN";

export interface DecisionSummary {
  decision_id: string;
  at: IsoInstant;
  trader: TraderId;
  approach: Approach;
  symbol: string;
  side: Side | null;
  outcome: DecisionOutcome;
  headline: string;
  chain: ControlChain;
}

export interface EvidenceItem {
  kind: "indicator" | "regime" | "news" | "calendar" | "knowledge" | "price";
  label: string;
  value: string;
  source: string;
  untrusted: boolean;
  data_origin: DataOrigin;
  /**
   * Status of the item at the instant of the decision. Only an admitted item counts as evidence; an excluded one
   * (a news item still in quarantine, for example) stays in the file for context with the reason of its exclusion.
   */
  admission: "ADMITTED" | "EXCLUDED";
  exclusion_reason?: string;
}

export interface ModelUse {
  model_ref: string;
  provider: string;
  role: string;
  input_tokens: number;
  output_tokens: number;
  cost_usd: DecimalString;
  latency_ms: number;
}

export interface CheckRow {
  engine: "RISK" | "COMPLIANCE";
  rule_id: string;
  passed: boolean;
  detail: string;
}

export interface DecisionDetail extends DecisionSummary {
  account_ref: string;
  strategy_id: string;
  horizon: StrategyHorizon;
  confidence: DecimalString | null;
  rationale: string[];
  evidence: EvidenceItem[];
  models: ModelUse[];
  checks: CheckRow[];
  intent: {
    entry: DecimalString | null;
    stop: DecimalString | null;
    target: DecimalString | null;
    volume_lots: DecimalString | null;
    risk_amount: DecimalString | null;
    risk_fraction: DecimalString | null;
  };
  command_id: string | null;
  execution: { price: DecimalString; slippage_points: number; ticket: string } | null;
}

export interface Position {
  ticket: string;
  trader: TraderId;
  account_ref: string;
  symbol: string;
  side: Side;
  volume_lots: DecimalString;
  entry: DecimalString;
  stop: DecimalString;
  target: DecimalString | null;
  last_price: DecimalString;
  unrealized: DecimalString;
  r_now: DecimalString;
  opened_at: IsoInstant;
  strategy_id: string;
  decision_id: string;
}

export interface DealRow {
  deal_ticket: string;
  trader: TraderId;
  account_ref: string;
  symbol: string;
  side: Side;
  entry: "IN" | "OUT";
  volume_lots: DecimalString;
  price: DecimalString;
  profit: DecimalString;
  commission: DecimalString;
  swap: DecimalString;
  fee: DecimalString;
  executed_at: IsoInstant;
  origin: "GATEWAY" | "GUARDIAN" | "BROKER";
}

export interface LedgerView {
  trader: TraderId;
  balance: DecimalString;
  equity: DecimalString;
  realized: DecimalString;
  unrealized: DecimalString;
  commission: DecimalString;
  swap: DecimalString;
  fee: DecimalString;
  manual_flows: DecimalString;
  available: DecimalString;
  reserve: DecimalString;
  sizing_capital: DecimalString;
  cycle_started_at: IsoInstant;
  targets: { threshold_fraction: DecimalString; reached_at: IsoInstant | null }[];
  daily: { day: IsoInstant; result: DecimalString }[];
}

export interface Candle {
  t: IsoInstant;
  o: DecimalString;
  h: DecimalString;
  l: DecimalString;
  c: DecimalString;
}

export interface Campaign {
  campaign_id: string;
  version: number;
  mode: "CONTROLLED_COMPARISON" | "FREE_RESEARCH";
  title: string;
  starts_at: IsoInstant;
  account_type: string;
  cost_model_version: string;
  common_conditions: { label: string; value: string }[];
  mandate_differences: string[];
  /**
   * Conditions that differ between A, B and C. A controlled comparison is valid only when this list is empty;
   * otherwise the results are shown side by side as not comparable, with each gap declared.
   */
  condition_gaps: { label: string; values: Record<"A" | "B" | "C", string>; effect: string }[];
}

export type ChatBlock =
  | { type: "text"; text: string }
  | { type: "decision"; decision_id: string }
  | { type: "metrics"; rows: { label: string; value: string; tone?: "pos" | "neg" }[] }
  | {
      type: "draft";
      title: string;
      changes: { field: string; current: string; proposed: string }[];
      rationale: string;
    }
  | { type: "evidence"; items: EvidenceItem[] };

export interface ChatMessageView {
  id: string;
  role: "owner" | "agent";
  at: IsoInstant;
  blocks: ChatBlock[];
}

export interface ChatThread {
  id: string;
  title: string;
  updated_at: IsoInstant;
  messages: ChatMessageView[];
}

export interface ExperimentView {
  experiment_id: string;
  title: string;
  hypothesis: string;
  strategy_id: string;
  state: "RUNNING" | "COMPLETED" | "ABANDONED";
  outcome: "POSITIVE" | "NEGATIVE" | "INCONCLUSIVE" | null;
  data_origin: DataOrigin;
  dataset: string;
  sealed_holdout: boolean;
  observations: number;
  mean_r: DecimalString | null;
  ci_low: DecimalString | null;
  ci_high: DecimalString | null;
  adjusted_p: DecimalString | null;
  started_at: IsoInstant;
  r_histogram: { bucket: string; count: number }[];
}

export interface StrategyView {
  strategy_id: string;
  version: string;
  title: string;
  horizon: StrategyHorizon;
  status: ValidationStatus;
  status_signed: boolean;
  last_change_at: IsoInstant;
  experiments: number;
}

export interface KnowledgeView {
  knowledge_id: string;
  statement: string;
  status: "HYPOTHESIS" | "SUPPORTED" | "REFUTED" | "DECAYED";
  confidence: DecimalString;
  scope: string;
  updated_at: IsoInstant;
  data_origins: DataOrigin[];
}

export interface ExposureView {
  exposure_id: string;
  dataset: string;
  price_source: string;
  period: string;
  kind: "DECLARED" | "EXPLORATORY" | "CONFIRMATORY";
  experiments: number;
}

export interface NewsItem {
  item_id: string;
  source_id: string;
  published_at: IsoInstant;
  title: string;
  summary: string;
  symbols: string[];
  quarantined: true;
}

export interface SourceView {
  source_id: string;
  name: string;
  kind: string;
  access: string;
  status: "CANDIDATE" | "ACTIVE" | "SUSPENDED" | "RETIRED";
  cost_monthly_usd: DecimalString;
  rights: Record<
    | "automated_collection"
    | "algorithmic_use"
    | "trading_decision"
    | "storage"
    | "send_to_ai_provider"
    | "model_training",
    boolean
  >;
  contribution: {
    trading_days: number;
    delta_net_r_per_decision: DecimalString | null;
    p_value: DecimalString | null;
    recommendation: "KEEP" | "WATCH" | "CANCEL";
  } | null;
}

export interface CalendarItem {
  event_id: string;
  time_utc: IsoInstant;
  currency: string;
  name: string;
  importance: "LOW" | "MODERATE" | "HIGH";
  actual: string | null;
  forecast: string | null;
  previous: string | null;
}

export interface RegimeView {
  symbol: string;
  regime: string;
  confidence: DecimalString;
  valid_until: IsoInstant;
  data_origin: DataOrigin;
}

export interface ModelView {
  model_ref: string;
  provider: string;
  kind: "LLM" | "ML" | "STATISTICAL";
  status: "CANDIDATE" | "SHADOW" | "ACTIVE" | "RETIRED";
  roles: string[];
  monthly_budget_usd: DecimalString;
  consumed_usd: DecimalString;
  calls: number;
  secret_ref: string | null;
}

export interface CostLine {
  line: string;
  month: DecimalString;
  cumulative: DecimalString;
  kind: "capital" | "income" | "expense" | "flow" | "net";
}

export interface SubscriptionView {
  name: string;
  category: string;
  monthly_usd: DecimalString;
  renews_at: IsoInstant;
  value_note: string;
}

export interface LimitUsage {
  trader: TraderId;
  limit: string;
  used: DecimalString;
  max: DecimalString;
  unit: string;
}

export interface IncidentView {
  incident_id: string;
  severity: Severity;
  title: string;
  opened_at: IsoInstant;
  resolved_at: IsoInstant | null;
  summary: string;
}

export interface MandateView {
  mandate_id: string;
  version: number;
  trader: TraderId;
  account_ref: string;
  mode: "DEMO";
  valid_from: IsoInstant;
  valid_until: IsoInstant;
  risk_per_trade: DecimalString;
  max_positions: number;
  max_trades_per_day: number;
  capital_floor: DecimalString;
  loss_budget: DecimalString;
  signed_by: string;
  signed_at: IsoInstant;
}

export interface MandateDraft {
  draft_id: string;
  title: string;
  origin: string;
  created_at: IsoInstant;
  changes: { field: string; current: string; proposed: string }[];
}
