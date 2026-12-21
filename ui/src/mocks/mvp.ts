/**
 * Maquette des écrans du MVP (Simulation, Résultats exploratoires, Incidents) : exemples fixes, typés par les types
 * générés de l'API de lecture, tous `SIMULATED`. Jamais une mesure, jamais lus depuis une base ni un fichier ; les
 * écrans les marquent « maquette ». Les montants sont nuls (« non lus »), comme en lecture réelle tant que leur lecture
 * n'est pas décidée.
 */
import type {
  AuditEntryView,
  DurableBlockView,
  ExploratoryResultView,
  RefusalView,
  SimulatedPositionView,
  SimulationChainView,
} from "@/api/generated";

const OWN = { origin: "SIMULATED", basis: "OWN" } as const;
const INTENT = { origin: "SIMULATED", basis: "INTENT" } as const;

export const MOCK_CHAINS: SimulationChainView[] = [
  {
    intent: {
      intent_id: "00000000-0000-7000-8000-000000000101",
      created_at: "2026-12-07T13:40:00Z",
      symbol: "EURUSD",
      side: "BUY",
      order_type: "MARKET",
      strategy_id: "breakout-h1",
      provenance: OWN,
    },
    risk: {
      decided_at: "2026-12-07T13:40:01Z",
      status: "REDUCED",
      volume_lots: "0.01",
      failed_rules: [],
      risk_amount: null,
      margin_required: null,
      ledger_equity_before: null,
      provenance: INTENT,
    },
    compliance: {
      decided_at: "2026-12-07T13:40:02Z",
      status: "ALLOWED",
      not_before: null,
      failed_rules: [],
      provenance: INTENT,
    },
    command: {
      created_at: "2026-12-07T13:40:03Z",
      expires_at: "2026-12-07T13:45:03Z",
      signed: true,
      provenance: INTENT,
    },
    execution: {
      reported_at: "2026-12-07T13:40:04Z",
      status: "FILLED",
      broker_retcode: 10009,
      fill_price: "1.08412",
      filled_volume_lots: "0.01",
      slippage_points: 2,
      broker_ticket_present: true,
      provenance: OWN,
    },
  },
  {
    intent: {
      intent_id: "00000000-0000-7000-8000-000000000102",
      created_at: "2026-12-07T14:10:00Z",
      symbol: "GBPUSD",
      side: "SELL",
      order_type: "MARKET",
      strategy_id: "mean-reversion-m15",
      provenance: OWN,
    },
    risk: {
      decided_at: "2026-12-07T14:10:01Z",
      status: "REJECTED",
      volume_lots: null,
      failed_rules: [{ rule_id: "max-open-risk" }],
      risk_amount: null,
      margin_required: null,
      ledger_equity_before: null,
      provenance: INTENT,
    },
    compliance: null,
    command: null,
    execution: null,
  },
];

export const MOCK_POSITIONS: SimulatedPositionView[] = [
  {
    trade_id: "00000000-0000-7000-8000-000000000201",
    symbol: "EURUSD",
    side: "BUY",
    status: "OPEN",
    opened_at: "2026-12-07T13:40:04Z",
    closed_at: null,
    volume_lots: "0.01",
    entry_price: "1.08412",
    exit_price: null,
    r_multiple: null,
    net_profit: null,
    provenance: OWN,
  },
];

export const MOCK_RESULTS: ExploratoryResultView[] = [
  {
    result_id: "00000000-0000-7000-8000-000000000301",
    experiment_id: "00000000-0000-7000-8000-000000000311",
    completed_at: "2026-12-06T18:00:00Z",
    status: "COMPLETED",
    decision: "INCONCLUSIVE",
    n_observations: 64,
    n_unit: "TRADES",
    trade_count: 64,
    depth_trading_days: 120,
    data_origins: ["SIMULATED"],
    provenance: OWN,
    admissibility: "NOT_ADMISSIBLE",
  },
  {
    result_id: "00000000-0000-7000-8000-000000000302",
    experiment_id: "00000000-0000-7000-8000-000000000312",
    completed_at: "2026-12-06T19:00:00Z",
    status: "ABORTED",
    decision: "INCONCLUSIVE",
    n_observations: 0,
    n_unit: "OBSERVATIONS",
    trade_count: null,
    depth_trading_days: null,
    data_origins: ["SIMULATED"],
    provenance: OWN,
    admissibility: "NOT_ADMISSIBLE",
  },
];

export const MOCK_BLOCKS: DurableBlockView[] = [
  {
    account_ref: "xm-demo-a",
    kind: "EVIDENCE_MISSING",
    posed_at: "2026-12-07T12:30:00Z",
    first_seq: 12,
    last_seq: 14,
    provenance: OWN,
  },
];

export const MOCK_REFUSALS: RefusalView[] = [
  {
    decided_at: "2026-12-07T14:10:01Z",
    engine: "RISK",
    intent_id: "00000000-0000-7000-8000-000000000102",
    failed_rules: [{ rule_id: "max-open-risk" }],
    provenance: INTENT,
  },
];

export const MOCK_AUDIT: AuditEntryView[] = [
  {
    seq: 7,
    occurred_at: "2026-12-07T14:20:00Z",
    actor: "control",
    category: "KILL_SWITCH",
    action: "kill_switch.checked",
    subject_id: null,
    provenance: { origin: "UNKNOWN", basis: "UNKNOWN" },
  },
];
