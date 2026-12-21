/**
 * Fictitious data for the milestone 4.1 mock-ups. Everything here is SIMULATED: no figure is a measure, no
 * account is connected, the clock is frozen. Nothing in this file may be presented as an XM result.
 * Amounts are generated as integers (hundredths) and converted to exact decimal strings.
 */
import type {
  AlertItem,
  AuditEvent,
  CalendarItem,
  Campaign,
  Candle,
  ChatThread,
  CostLine,
  DealRow,
  DecisionDetail,
  DecisionOutcome,
  DecisionSummary,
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
  SeriesPoint,
  ServiceStatus,
  SourceView,
  StrategyView,
  SubscriptionView,
  TraderId,
  TraderSummary,
} from "@/domain/types";
import { fromUnits, isoMinus, seeded } from "./random";

export const MOCK_NOW = "2026-12-07T14:30:00Z";
export const MOCK_ENVIRONMENT = "SIMULATION" as const;

interface TraderSeed {
  id: TraderId;
  letter: "A" | "B" | "C";
  approach: TraderSummary["approach"];
  mandate: string;
  drift: number;
  vol: number;
  seed: number;
  trades: number;
  wins: number;
  meanR: string;
  directCosts: string;
  openPositions: number;
}

const TRADER_SEEDS: TraderSeed[] = [
  {
    id: "trader-a",
    letter: "A",
    approach: "DETERMINISTIC",
    mandate: "m1-demo",
    drift: 0.9,
    vol: 38,
    seed: 11,
    trades: 41,
    wins: 20,
    meanR: "0.14",
    directCosts: "0.00",
    openPositions: 1,
  },
  {
    id: "trader-b",
    letter: "B",
    approach: "HYBRID",
    mandate: "hybrid-demo",
    drift: 0.35,
    vol: 44,
    seed: 23,
    trades: 37,
    wins: 17,
    meanR: "0.06",
    directCosts: "3.84",
    openPositions: 2,
  },
  {
    id: "trader-c",
    letter: "C",
    approach: "AGENT",
    mandate: "agent-demo",
    drift: -0.55,
    vol: 61,
    seed: 37,
    trades: 52,
    wins: 22,
    meanR: "-0.09",
    directCosts: "11.62",
    openPositions: 1,
  },
];

const POINTS = 180; // 4-hour points over 30 calendar days

function equitySeries(seed: number, drift: number, vol: number): { series: SeriesPoint[]; units: number[] } {
  const rnd = seeded(seed);
  let cents = 10_000;
  const units: number[] = [];
  const series: SeriesPoint[] = [];
  for (let i = 0; i < POINTS; i++) {
    const shock = (rnd() + rnd() + rnd() - 1.5) * vol;
    cents = Math.max(7_000, Math.round(cents + drift * 4 + shock));
    units.push(cents);
    series.push({ t: isoMinus(MOCK_NOW, (POINTS - 1 - i) * 240), v: fromUnits(cents) });
  }
  return { series, units };
}

function maxDrawdownFraction(units: number[]): string {
  let peak = units[0] ?? 0;
  let worst = 0;
  for (const u of units) {
    peak = Math.max(peak, u);
    worst = Math.max(worst, (peak - u) / peak);
  }
  return fromUnits(Math.round(worst * 10_000), 4);
}

export const traders: TraderSummary[] = TRADER_SEEDS.map((t) => {
  const { series, units } = equitySeries(t.seed, t.drift, t.vol);
  const last = units[units.length - 1] ?? 10_000;
  const result = last - 10_000;
  const lowest = Math.min(...units);
  return {
    id: t.id,
    label: `Trader ${t.letter}`,
    letter: t.letter,
    approach: t.approach,
    account_ref: `xm-demo-${t.letter.toLowerCase()}`,
    mandate_id: t.mandate,
    mandate_version: 3,
    capital_reference: "100.00",
    equity: fromUnits(last),
    trading_result: fromUnits(result),
    result_fraction: fromUnits(result, 4),
    direct_costs: t.directCosts,
    max_drawdown_fraction: maxDrawdownFraction(units),
    loss_budget_total: "100.00",
    loss_budget_consumed: fromUnits(Math.max(0, 10_000 - lowest)),
    open_positions: t.openPositions,
    trades: t.trades,
    wins: t.wins,
    mean_r: t.meanR,
    state: "ACTIVE",
    equity_series: series,
  };
});

export const services: ServiceStatus[] = [
  {
    id: "mt5",
    name: "Connecteur MT5",
    state: "ok",
    detail: "3 sessions de démo, horloge du serveur mesurée",
    since: isoMinus(MOCK_NOW, 2_880),
    version: "1.4.0",
  },
  {
    id: "collect",
    name: "Collecte XM",
    state: "pending",
    detail: "Non déployée",
    since: isoMinus(MOCK_NOW, 10_080),
    milestone: "1.5",
  },
  {
    id: "control",
    name: "Risk et Compliance Engine",
    state: "ok",
    detail: "Dernière décision il y a 4 min",
    since: isoMinus(MOCK_NOW, 2_870),
    version: "1.6.0",
  },
  {
    id: "gateway",
    name: "Passerelle d'exécution",
    state: "ok",
    detail: "Aucune commande en attente",
    since: isoMinus(MOCK_NOW, 2_870),
    version: "1.7.0",
  },
  {
    id: "guardian",
    name: "Gardien MQL5",
    state: "degraded",
    detail: "Battement en retard de 42 s sur xm-demo-c",
    since: isoMinus(MOCK_NOW, 18),
  },
  {
    id: "agent",
    name: "AI Trader (C)",
    state: "ok",
    detail: "Actif ; pause de 30 min levée à 12:30 UTC",
    since: isoMinus(MOCK_NOW, 120),
    version: "3.5.0",
  },
  {
    id: "lab",
    name: "AI Research Lab",
    state: "ok",
    detail: "2 expériences en cours",
    since: isoMinus(MOCK_NOW, 4_320),
    version: "2.4.0",
  },
  {
    id: "notify",
    name: "Notifications",
    state: "ok",
    detail: "Telegram et courriel",
    since: isoMinus(MOCK_NOW, 5_000),
  },
];

export const alerts: AlertItem[] = [
  {
    alert_id: "al-1",
    severity: "WARNING",
    code: "GUARDIAN_HEARTBEAT_LATE",
    message: "Battement du gardien en retard de 42 s sur xm-demo-c.",
    raised_at: isoMinus(MOCK_NOW, 18),
    source: "Gardien MQL5",
    account_ref: "xm-demo-c",
  },
  {
    alert_id: "al-2",
    severity: "INFO",
    code: "CONSECUTIVE_LOSSES_PAUSE",
    message: "Trader C : entrées en pause 30 min après 3 pertes consécutives (levée à 12:30 UTC).",
    raised_at: isoMinus(MOCK_NOW, 150),
    source: "Risk Engine",
    account_ref: "xm-demo-c",
  },
  {
    alert_id: "al-3",
    severity: "INFO",
    code: "TARGET_REACHED",
    message:
      "Trader A : repère +5 % atteint sur l'équité ; action du mandat : poursuivre sans hausse de taille.",
    raised_at: isoMinus(MOCK_NOW, 640),
    source: "Gestionnaire de cycles",
    account_ref: "xm-demo-a",
  },
];

type DecisionSeed = [string, number, TraderId, string, "BUY" | "SELL" | null, DecisionOutcome, string];

const DECISION_SEEDS: DecisionSeed[] = [
  [
    "d-1042",
    4,
    "trader-c",
    "XAUUSD",
    "BUY",
    "EXECUTED",
    "Rebond sur support après l'ISM, régime de tendance haussière",
  ],
  [
    "d-1041",
    22,
    "trader-b",
    "EURUSD",
    "SELL",
    "REFUSED_RISK",
    "Cassure confirmée par le modèle ; risque ouvert total dépassé",
  ],
  [
    "d-1040",
    41,
    "trader-c",
    "GBPUSD",
    null,
    "NO_TRADE",
    "Abstention : spread 2,6 fois la médiane, régime incertain",
  ],
  [
    "d-1039",
    58,
    "trader-a",
    "XAUUSD",
    "BUY",
    "EXECUTED",
    "Cassure du range d'ouverture de Londres (XAU-ORB)",
  ],
  [
    "d-1038",
    77,
    "trader-c",
    "USDJPY",
    "SELL",
    "REFUSED_COMPLIANCE",
    "Entrée proposée dans la fenêtre d'annonce de la BoJ",
  ],
  [
    "d-1037",
    96,
    "trader-c",
    "XAUUSD",
    "SELL",
    "EXECUTED",
    "Retournement intrajournalier, divergence du momentum",
  ],
  [
    "d-1036",
    130,
    "trader-b",
    "EURUSD",
    "BUY",
    "EXECUTED",
    "Retour à la moyenne validé par le filtre de régime",
  ],
  [
    "d-1035",
    162,
    "trader-a",
    "XAUUSD",
    null,
    "NO_TRADE",
    "Pas de cassure du range avant la fin de la fenêtre",
  ],
  ["d-1034", 205, "trader-c", "EURGBP", "BUY", "EXECUTED", "Range, objectif au milieu de la bande"],
  ["d-1033", 260, "trader-b", "USDCHF", "SELL", "EXECUTED", "Tendance baissière confirmée sur H4"],
  [
    "d-1032",
    311,
    "trader-c",
    "XAUUSD",
    "BUY",
    "UNKNOWN",
    "Délai de réponse du terminal, réconciliation sans renvoi",
  ],
  ["d-1031", 380, "trader-a", "XAUUSD", "SELL", "EXECUTED", "Cassure baissière du range de New York"],
];

function chainFor(outcome: DecisionOutcome): DecisionSummary["chain"] {
  switch (outcome) {
    case "EXECUTED":
      return {
        intent: "passed",
        risk: "passed",
        compliance: "passed",
        command: "passed",
        execution: "passed",
      };
    case "REFUSED_RISK":
      return {
        intent: "passed",
        risk: "refused",
        compliance: "skipped",
        command: "skipped",
        execution: "skipped",
      };
    case "REFUSED_COMPLIANCE":
      return {
        intent: "passed",
        risk: "passed",
        compliance: "refused",
        command: "skipped",
        execution: "skipped",
      };
    case "NO_TRADE":
      return {
        intent: "skipped",
        risk: "skipped",
        compliance: "skipped",
        command: "skipped",
        execution: "skipped",
      };
    case "UNKNOWN":
      return {
        intent: "passed",
        risk: "passed",
        compliance: "passed",
        command: "passed",
        execution: "pending",
      };
  }
}

const APPROACH_OF: Record<TraderId, TraderSummary["approach"]> = {
  "trader-a": "DETERMINISTIC",
  "trader-b": "HYBRID",
  "trader-c": "AGENT",
};

export const decisions: DecisionSummary[] = DECISION_SEEDS.map(
  ([id, ago, trader, symbol, side, outcome, headline]) => ({
    decision_id: id,
    at: isoMinus(MOCK_NOW, ago),
    trader,
    approach: APPROACH_OF[trader],
    symbol,
    side,
    outcome,
    headline,
    chain: chainFor(outcome),
  }),
);

/** Fictitious last quotes at MOCK_NOW: the candles end on them and every open position is valued at them. */
export const LAST_PRICE: Record<string, string> = {
  XAUUSD: "2652.10",
  EURUSD: "1.08371",
  GBPUSD: "1.27120",
  USDJPY: "151.284",
  EURGBP: "0.85310",
  USDCHF: "0.88102",
};
const DIGITS: Record<string, number> = {
  USD: 2,
  XAUUSD: 2,
  EURUSD: 5,
  GBPUSD: 5,
  USDJPY: 3,
  EURGBP: 5,
  USDCHF: 5,
};

/**
 * Plan of each decision that proposed a trade: intended entry and stop distance in price units of the last digit,
 * target at `targetR` times the risk, volume in hundredths of a lot, open risk of the same trader before it. The
 * stop, target, risk amount and P&L are computed from these values, never typed, so they always agree.
 */
interface TradePlan {
  entryUnits: number;
  stopUnits: number;
  targetR: number;
  volumeHundredths: number;
  openRiskBeforeCents: number;
}
const PLANS: Record<string, TradePlan> = {
  "d-1042": { entryUnits: 265_040, stopUnits: 195, targetR: 2, volumeHundredths: 1, openRiskBeforeCents: 0 },
  "d-1041": {
    entryUnits: 108_390,
    stopUnits: 195,
    targetR: 2,
    volumeHundredths: 1,
    openRiskBeforeCents: 200,
  },
  "d-1039": {
    entryUnits: 264_920,
    stopUnits: 190,
    targetR: 2.5,
    volumeHundredths: 1,
    openRiskBeforeCents: 0,
  },
  "d-1038": { entryUnits: 151_284, stopUnits: 295, targetR: 2, volumeHundredths: 1, openRiskBeforeCents: 0 },
  "d-1037": { entryUnits: 265_580, stopUnits: 190, targetR: 2, volumeHundredths: 1, openRiskBeforeCents: 0 },
  "d-1036": {
    entryUnits: 108_412,
    stopUnits: 100,
    targetR: 2,
    volumeHundredths: 1,
    openRiskBeforeCents: 100,
  },
  "d-1034": { entryUnits: 85_310, stopUnits: 153, targetR: 1.5, volumeHundredths: 1, openRiskBeforeCents: 0 },
  "d-1033": { entryUnits: 88_240, stopUnits: 88, targetR: 2, volumeHundredths: 1, openRiskBeforeCents: 0 },
  "d-1032": { entryUnits: 264_115, stopUnits: 195, targetR: 2, volumeHundredths: 1, openRiskBeforeCents: 0 },
  "d-1031": { entryUnits: 263_860, stopUnits: 180, targetR: 2, volumeHundredths: 1, openRiskBeforeCents: 0 },
};

function priceUnits(symbol: string, price: string): number {
  return Math.round(Number(price) * 10 ** (DIGITS[symbol] ?? 5));
}

/**
 * Amount in USD cents of a price move of `units` (last digit) on `volumeHundredths` hundredths of a lot. Gold:
 * 100 oz per lot; currency pairs: 100 000 units per lot; the quote currency is converted at `rate` (the pair's
 * own price for USDJPY and USDCHF, GBPUSD for EURGBP).
 */
function moveToUsdCents(symbol: string, units: number, volumeHundredths: number, rate: number): number {
  const minor = symbol === "USDJPY" ? units * volumeHundredths * 100 : units * volumeHundredths;
  if (symbol === "USDJPY" || symbol === "USDCHF") return Math.round(minor / rate);
  if (symbol === "EURGBP") return Math.round(minor * Number(LAST_PRICE.GBPUSD));
  return minor;
}

interface Levels {
  entry: string;
  stop: string;
  target: string;
  volume: string;
  riskCents: number;
}

function levelsOf(decisionId: string, symbol: string, side: "BUY" | "SELL"): Levels | null {
  const plan = PLANS[decisionId];
  if (!plan) return null;
  const digits = DIGITS[symbol] ?? 5;
  const dir = side === "BUY" ? 1 : -1;
  const rate = plan.entryUnits / 10 ** digits;
  return {
    entry: fromUnits(plan.entryUnits, digits),
    stop: fromUnits(plan.entryUnits - dir * plan.stopUnits, digits),
    target: fromUnits(plan.entryUnits + dir * Math.round(plan.stopUnits * plan.targetR), digits),
    volume: fromUnits(plan.volumeHundredths, 2),
    riskCents: moveToUsdCents(symbol, plan.stopUnits, plan.volumeHundredths, rate),
  };
}

function pct(cents: number, sizingCents: number): string {
  return (Math.round((cents / sizingCents) * 10_000) / 100).toFixed(2).replace(".", ",");
}

const STRATEGY_OF: Record<TraderId, string> = {
  "trader-a": "xau-orb",
  "trader-b": "hybrid-meanrev",
  "trader-c": "agent-discretionary",
};

function decisionDetail(summary: DecisionSummary): DecisionDetail {
  const levels = summary.side ? levelsOf(summary.decision_id, summary.symbol, summary.side) : null;
  const trader = traders.find((t) => t.id === summary.trader);
  const sizingCents = trader ? priceUnits("USD", ledgerFor(trader).sizing_capital) : 10_000;
  const riskCents = levels?.riskCents ?? 0;
  const openBefore = PLANS[summary.decision_id]?.openRiskBeforeCents ?? 0;
  const traded = summary.outcome !== "NO_TRADE" && levels !== null;
  const agent = summary.approach === "AGENT";
  const hybrid = summary.approach === "HYBRID";
  const detail: DecisionDetail = {
    ...summary,
    account_ref: `xm-demo-${summary.trader.slice(-1)}`,
    strategy_id: STRATEGY_OF[summary.trader],
    horizon: "INTRADAY",
    confidence: agent ? "0.62" : hybrid ? "0.58" : null,
    rationale: [`${summary.headline}.`],
    evidence: [
      {
        kind: "price",
        label: "Prix au moment de la décision",
        value: levels?.entry ?? LAST_PRICE[summary.symbol] ?? "",
        source: "Flux de cotations (fictif)",
        untrusted: false,
        data_origin: "SIMULATED",
        admission: "ADMITTED",
      },
      {
        kind: "regime",
        label: "Régime H1",
        value: "Tendance haussière, confiance 0,71",
        source: "Modèle de régimes 2.3",
        untrusted: false,
        data_origin: "SIMULATED",
        admission: "ADMITTED",
      },
    ],
    models: agent
      ? [
          {
            model_ref: "claude-opus-5-5",
            provider: "anthropic",
            role: "TRADER",
            input_tokens: 18_420,
            output_tokens: 1_312,
            cost_usd: "0.1184",
            latency_ms: 6_840,
          },
        ]
      : hybrid
        ? [
            {
              model_ref: "classifier-gbm-v4",
              provider: "internal",
              role: "SIGNAL",
              input_tokens: 0,
              output_tokens: 0,
              cost_usd: "0.0000",
              latency_ms: 42,
            },
          ]
        : [],
    checks: traded
      ? [
          {
            engine: "RISK",
            rule_id: "risk_per_trade",
            passed: true,
            detail: `${pct(riskCents, sizingCents)} % ≤ 2,00 % du capital de dimensionnement (${trader ? ledgerFor(trader).sizing_capital.replace(".", ",") : "100,00"} USD)`,
          },
          {
            engine: "RISK",
            rule_id: "open_risk_total",
            passed: summary.outcome !== "REFUSED_RISK",
            detail:
              summary.outcome === "REFUSED_RISK"
                ? `${pct(openBefore + riskCents, sizingCents)} % > 3,00 % (1,5 × risque par trade ; ${pct(openBefore, sizingCents)} % déjà ouverts)`
                : `${pct(openBefore + riskCents, sizingCents)} % ≤ 3,00 %`,
          },
          {
            engine: "RISK",
            rule_id: "server_stop_present",
            passed: true,
            detail: "Stop serveur fourni ; un stop ne s'élargit jamais",
          },
          {
            engine: "COMPLIANCE",
            rule_id: "news_window",
            passed: summary.outcome !== "REFUSED_COMPLIANCE",
            detail:
              summary.outcome === "REFUSED_COMPLIANCE"
                ? "Annonce BoJ à 14:30 UTC : fenêtre de 15 min"
                : "Aucune annonce majeure dans la fenêtre",
          },
          {
            engine: "COMPLIANCE",
            rule_id: "request_rate",
            passed: true,
            detail: "12 requêtes sur 60 autorisées par minute",
          },
        ]
      : [],
    intent: levels
      ? {
          entry: levels.entry,
          stop: levels.stop,
          target: levels.target,
          volume_lots: levels.volume,
          risk_amount: fromUnits(riskCents),
          risk_fraction: fromUnits(Math.round((riskCents / sizingCents) * 10_000), 4),
        }
      : { entry: null, stop: null, target: null, volume_lots: null, risk_amount: null, risk_fraction: null },
    command_id:
      summary.chain.command === "passed"
        ? `0193f2a1-7c3e-7b2a-9f10-00000000${summary.decision_id.slice(2)}`
        : null,
    execution:
      summary.outcome === "EXECUTED"
        ? { price: levels?.entry ?? "", slippage_points: 0, ticket: `5${summary.decision_id.slice(2)}088` }
        : null,
  };
  if (summary.decision_id === "d-1042") {
    detail.rationale = [
      "Le prix revient tester le support de 2 648 après la publication de l'ISM manufacturier, sous les attentes (calendrier MT5).",
      "Le régime H1 reste en tendance haussière (confiance 0,71) et la volatilité réalisée est dans la moyenne des 20 dernières séances : la configuration correspond à la connaissance K-118.",
      "Stop sous le support, objectif à deux fois le risque. Taille calculée par le Risk Engine sur le capital de dimensionnement plafonné à 100 USD : volume minimal de 0,01 lot, risque de 1,95 USD.",
      "La dépêche « Le dollar recule après un ISM décevant » était en quarantaine à 14:26 : elle figure au dossier pour le contexte, mais n'a pas servi de preuve.",
    ];
    detail.evidence.push(
      {
        kind: "calendar",
        label: "ISM manufacturier (USD)",
        value: "Publié 47,9 ; prévu 49,2",
        source: "Calendrier MT5 (fictif)",
        untrusted: false,
        data_origin: "SIMULATED",
        admission: "ADMITTED",
      },
      {
        kind: "news",
        label: "« Le dollar recule après un ISM décevant »",
        value: "Sentiment USD négatif (non retenu)",
        source: "newswire-demo",
        untrusted: true,
        data_origin: "SIMULATED",
        admission: "EXCLUDED",
        exclusion_reason:
          "En quarantaine à l'instant de la décision : source non vérifiée, contenu non fiable. Consignée pour le contexte, sans valeur de preuve.",
      },
      {
        kind: "knowledge",
        label: "K-118 : rebonds en tendance après une surprise macroéconomique",
        value: "Soutenue, confiance 0,64",
        source: "AI Research Lab",
        untrusted: false,
        data_origin: "SIMULATED",
        admission: "ADMITTED",
      },
    );
  }
  return detail;
}

/** Open positions: the executed decisions still open at MOCK_NOW, valued at the last quote. */
const OPEN: [decisionId: string, ticketSuffix: string][] = [
  ["d-1042", "1042"],
  ["d-1039", "1039"],
  ["d-1036", "1036"],
  ["d-1033", "1033"],
];

export const positions: Position[] = OPEN.flatMap(([id]) => {
  const d = decisions.find((x) => x.decision_id === id);
  if (!d?.side) return [];
  const levels = levelsOf(id, d.symbol, d.side);
  const plan = PLANS[id];
  if (!levels || !plan) return [];
  const last = LAST_PRICE[d.symbol] ?? levels.entry;
  const dir = d.side === "BUY" ? 1 : -1;
  const moveUnits = dir * (priceUnits(d.symbol, last) - plan.entryUnits);
  const lastRate = Number(last);
  return [
    {
      ticket: `5${id.slice(2)}088`,
      trader: d.trader,
      account_ref: `xm-demo-${d.trader.slice(-1)}`,
      symbol: d.symbol,
      side: d.side,
      volume_lots: levels.volume,
      entry: levels.entry,
      stop: levels.stop,
      target: levels.target,
      last_price: last,
      unrealized: fromUnits(moveToUsdCents(d.symbol, moveUnits, plan.volumeHundredths, lastRate)),
      r_now: (Math.round((moveUnits / plan.stopUnits) * 100) / 100).toFixed(2),
      opened_at: d.at,
      strategy_id: STRATEGY_OF[d.trader],
      decision_id: id,
    },
  ];
});

const SYMBOLS = ["XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "EURGBP", "USDCHF"];
const TRADER_IDS: TraderId[] = ["trader-a", "trader-b", "trader-c"];

/** Close of the M15 candle covering `at`: a past deal is priced at the market of its time, not at the last quote. */
function priceAt(symbol: string, at: string): string {
  const t = Date.parse(at);
  const candles = candlesFor(symbol);
  const candle = candles.find((c) => Date.parse(c.t) <= t && t < Date.parse(c.t) + 15 * 60_000);
  return candle?.c ?? candles[0]?.o ?? LAST_PRICE[symbol] ?? "1.00000";
}

export const deals: DealRow[] = (() => {
  const rnd = seeded(91);
  const rows: DealRow[] = [];
  for (let i = 0; i < 48; i++) {
    const trader = TRADER_IDS[i % 3] ?? "trader-a";
    const symbol =
      trader === "trader-a" ? "XAUUSD" : (SYMBOLS[Math.floor(rnd() * SYMBOLS.length)] ?? "EURUSD");
    const isOut = i % 2 === 0;
    rows.push({
      deal_ticket: String(61_004_800 - i * 37),
      trader,
      account_ref: `xm-demo-${trader.slice(-1)}`,
      symbol,
      side: rnd() > 0.5 ? "BUY" : "SELL",
      entry: isOut ? "OUT" : "IN",
      volume_lots: "0.02",
      price: priceAt(symbol, isoMinus(MOCK_NOW, 30 + i * 47)),
      profit: isOut ? fromUnits(Math.round((rnd() - 0.45) * 900)) : "0.00",
      commission: "0.00",
      swap: isOut && i % 6 === 0 ? "-0.12" : "0.00",
      fee: "0.00",
      executed_at: isoMinus(MOCK_NOW, 30 + i * 47),
      origin: i === 9 ? "GUARDIAN" : "GATEWAY",
    });
  }
  return rows;
})();

export function ledgerFor(trader: TraderSummary): LedgerView {
  const rnd = seeded(trader.letter.charCodeAt(0));
  const unrealizedUnits = positions
    .filter((p) => p.trader === trader.id)
    .reduce((sum, p) => sum + Math.round(Number(p.unrealized) * 100), 0);
  const equityUnits = Math.round(Number(trader.equity) * 100);
  const balanceUnits = equityUnits - unrealizedUnits;
  return {
    trader: trader.id,
    balance: fromUnits(balanceUnits),
    equity: trader.equity,
    realized: fromUnits(balanceUnits - 10_000 + 36),
    unrealized: fromUnits(unrealizedUnits),
    commission: "0.00",
    swap: "-0.36",
    fee: "0.00",
    manual_flows: "0.00",
    available: fromUnits(Math.round(equityUnits * 0.82)),
    reserve: "0.00",
    sizing_capital: fromUnits(Math.min(10_000, balanceUnits)),
    cycle_started_at: "2026-11-02T00:00:00Z",
    targets: [
      { threshold_fraction: "0.05", reached_at: trader.letter === "A" ? isoMinus(MOCK_NOW, 640) : null },
      { threshold_fraction: "0.25", reached_at: null },
      { threshold_fraction: "0.50", reached_at: null },
      { threshold_fraction: "1.00", reached_at: null },
      { threshold_fraction: "2.00", reached_at: null },
    ],
    daily: Array.from({ length: 22 }, (_, i) => ({
      day: isoMinus("2026-12-07T00:00:00Z", (21 - i) * 1_440),
      result: fromUnits(Math.round((rnd() - 0.47) * 420 + (trader.letter === "C" ? -25 : 15))),
    })),
  };
}

export const decisionDetails: DecisionDetail[] = decisions.map(decisionDetail);

export function candlesFor(symbol: string, count = 160): Candle[] {
  const rnd = seeded(symbol.length * 97 + symbol.charCodeAt(0));
  const scale = DIGITS[symbol] ?? 5;
  const lastUnits = priceUnits(symbol, LAST_PRICE[symbol] ?? "1.00000");
  const step = Math.max(1, Math.round(lastUnits * 0.0009));
  const raw: { o: number; h: number; l: number; c: number }[] = [];
  let price = 0;
  for (let i = 0; i < count; i++) {
    const open = price;
    const close = Math.round(open + (rnd() - 0.48) * step * 2);
    raw.push({
      o: open,
      c: close,
      h: Math.max(open, close) + Math.round(rnd() * step),
      l: Math.min(open, close) - Math.round(rnd() * step),
    });
    price = close;
  }
  // Shift the walk so that the last close is the last quote, then widen the candle of each open position so that
  // its entry lies inside the range traded at that time.
  const shift = lastUnits - (raw.at(-1)?.c ?? 0);
  const times = raw.map((_, i) => isoMinus(MOCK_NOW, (count - 1 - i) * 15));
  const candles = raw.map((r) => ({ o: r.o + shift, h: r.h + shift, l: r.l + shift, c: r.c + shift }));
  for (const p of positions.filter((x) => x.symbol === symbol)) {
    const entry = priceUnits(symbol, p.entry);
    const at = Date.parse(p.opened_at);
    const index = times.findIndex((t) => Date.parse(t) <= at && at < Date.parse(t) + 15 * 60_000);
    const candle = candles[index === -1 ? candles.length - 1 : index];
    if (candle) {
      candle.h = Math.max(candle.h, entry);
      candle.l = Math.min(candle.l, entry);
    }
    // A position still open has touched neither its stop nor its target since the entry: clip the later candles
    // strictly inside that band.
    const stop = priceUnits(symbol, p.stop);
    const target = priceUnits(symbol, p.target ?? p.stop);
    const floor = Math.min(stop, target) + 1;
    const ceiling = Math.max(stop, target) - 1;
    for (let i = Math.max(0, index) + 1; i < candles.length; i++) {
      const c = candles[i];
      if (!c) continue;
      const clip = (v: number) => Math.min(ceiling, Math.max(floor, v));
      c.o = clip(c.o);
      c.c = clip(c.c);
      c.h = clip(c.h);
      c.l = clip(c.l);
    }
  }
  return candles.map((c, i) => ({
    t: times[i] ?? MOCK_NOW,
    o: fromUnits(c.o, scale),
    h: fromUnits(c.h, scale),
    l: fromUnits(c.l, scale),
    c: fromUnits(c.c, scale),
  }));
}

export const overview: Overview = {
  services,
  integrity: {
    last_verify_at: isoMinus(MOCK_NOW, 52),
    verify_ok: true,
    checkpoint_at: isoMinus(MOCK_NOW, 290),
    checkpoint_ok: true,
  },
  kill_switch: { availability: "AVAILABLE", level: "NONE" },
  traders,
  alerts,
  recent_decisions: decisions.slice(0, 6),
  costs_month: { ai: "17.17", data: "29.00", infra: "41.00", total: "87.17", budget: "95.00" },
  sessions: [
    { name: "Sydney", opens_utc: "22:00", closes_utc: "07:00", open: false },
    { name: "Tokyo", opens_utc: "00:00", closes_utc: "09:00", open: false },
    { name: "Londres", opens_utc: "08:00", closes_utc: "17:00", open: true },
    { name: "New York", opens_utc: "13:00", closes_utc: "22:00", open: true },
  ],
};

export const campaign: Campaign = {
  campaign_id: "abc-2026-q4",
  version: 2,
  mode: "CONTROLLED_COMPARISON",
  title: "Comparaison A/B/C, quatrième trimestre 2026",
  starts_at: "2026-11-02T00:00:00Z",
  account_type: "declared-per-account",
  cost_model_version: "1.2.0",
  common_conditions: [
    { label: "Capital de référence", value: "100,00 USD par trader" },
    { label: "Budget de perte", value: "100,00 USD par trader" },
    { label: "Risque par trade", value: "2,00 % (mandat M1)" },
    { label: "Univers", value: "FX majeures et métaux" },
    { label: "Horizons", value: "Scalping, intrajournalier, swing" },
    { label: "Cycle", value: "Continu, sans remise à niveau" },
    { label: "Modèle de coûts", value: "Version 1.2.0" },
  ],
  mandate_differences: [],
  condition_gaps: [
    {
      label: "Type de compte (déclaré par le propriétaire)",
      values: { A: "Ultra Low Standard", B: "Standard", C: "Standard" },
      effect:
        "Spreads et frais différents : les résultats de A ne se comparent pas directement à ceux de B et C.",
    },
  ],
};

export const threads: ChatThread[] = [
  {
    id: "th-1",
    title: "Pourquoi l'achat d'or de 14:26 ?",
    updated_at: isoMinus(MOCK_NOW, 1),
    messages: [
      {
        id: "m1",
        role: "owner",
        at: isoMinus(MOCK_NOW, 3),
        blocks: [
          {
            type: "text",
            text: "Pourquoi as-tu acheté de l'or à 14:26 alors que le trader A était déjà acheteur ?",
          },
        ],
      },
      {
        id: "m2",
        role: "agent",
        at: isoMinus(MOCK_NOW, 2),
        blocks: [
          {
            type: "text",
            text: "Ma décision est indépendante de celle du trader A : je ne lis ni ses signaux ni ses positions. Deux éléments admis ont compté ; la dépêche, encore en quarantaine à 14:26, n'est citée que pour le contexte :",
          },
          { type: "evidence", items: decisionDetails[0]?.evidence.slice(2) ?? [] },
          { type: "decision", decision_id: "d-1042" },
          {
            type: "text",
            text: "Le Risk Engine a calculé la taille sur 100 USD de capital de dimensionnement ; le risque ouvert total reste sous la limite de 1,5 fois le risque par trade.",
          },
        ],
      },
      {
        id: "m3",
        role: "owner",
        at: isoMinus(MOCK_NOW, 1),
        blocks: [{ type: "text", text: "Et tes trois pertes de ce matin ?" }],
      },
      {
        id: "m4",
        role: "agent",
        at: isoMinus(MOCK_NOW, 1),
        blocks: [
          {
            type: "metrics",
            rows: [
              { label: "Pertes consécutives (matinée)", value: "3" },
              { label: "Résultat cumulé", value: "−4,86 USD", tone: "neg" },
              { label: "R moyen", value: "−0,82 R", tone: "neg" },
              { label: "Pause appliquée", value: "30 min (règle du mandat)" },
            ],
          },
          {
            type: "text",
            text: "Les trois entrées étaient des retournements sur USDJPY dans un régime que j'ai mal classé. Je propose d'exclure ce type d'entrée quand la confiance du régime est inférieure à 0,55. Je vous le soumets en brouillon : rien ne change sans votre signature.",
          },
          {
            type: "draft",
            title: "Filtre de confiance du régime pour les retournements",
            rationale:
              "Trois pertes sur des retournements USDJPY avec une confiance de régime de 0,41 à 0,49.",
            changes: [
              { field: "Confiance minimale du régime (retournements)", current: "aucune", proposed: "0,55" },
              { field: "Portée", current: "—", proposed: "Trader C seulement, recherche libre d'abord" },
            ],
          },
        ],
      },
    ],
  },
  { id: "th-2", title: "Revue de la semaine 49", updated_at: isoMinus(MOCK_NOW, 1_500), messages: [] },
  { id: "th-3", title: "Coût des appels de modèles", updated_at: isoMinus(MOCK_NOW, 4_400), messages: [] },
];

function histogram(seed: number, shift: number): ExperimentView["r_histogram"] {
  const rnd = seeded(seed);
  const buckets = ["−2", "−1,5", "−1", "−0,5", "0", "0,5", "1", "1,5", "2", "2,5"];
  return buckets.map((bucket, i) => ({
    bucket,
    count: Math.max(0, Math.round(18 * Math.exp(-((i - 4 - shift) ** 2) / 6) + rnd() * 5)),
  }));
}

export const experiments: ExperimentView[] = [
  {
    experiment_id: "exp-0217",
    title: "XAU-ORB : filtre de volatilité d'ouverture",
    hypothesis: "Ignorer les ranges d'ouverture plus étroits que 0,4 ATR améliore le R moyen net de coûts.",
    strategy_id: "xau-orb",
    state: "COMPLETED",
    outcome: "POSITIVE",
    data_origin: "SIMULATED",
    dataset: "xau-m5-sim-v3",
    sealed_holdout: false,
    observations: 412,
    mean_r: "0.11",
    ci_low: "0.02",
    ci_high: "0.20",
    adjusted_p: "0.031",
    started_at: isoMinus(MOCK_NOW, 9_000),
    r_histogram: histogram(5, 0.3),
  },
  {
    experiment_id: "exp-0216",
    title: "Retour à la moyenne EURUSD après l'ouverture de Londres",
    hypothesis: "Les excès de plus de 1,5 écart-type à 08:30 UTC se résorbent avant 11:00.",
    strategy_id: "hybrid-meanrev",
    state: "COMPLETED",
    outcome: "NEGATIVE",
    data_origin: "SIMULATED",
    dataset: "eurusd-m5-sim-v2",
    sealed_holdout: false,
    observations: 388,
    mean_r: "-0.04",
    ci_low: "-0.12",
    ci_high: "0.04",
    adjusted_p: "0.71",
    started_at: isoMinus(MOCK_NOW, 12_000),
    r_histogram: histogram(9, -0.4),
  },
  {
    experiment_id: "exp-0218",
    title: "Surprises ISM et rebonds de l'or",
    hypothesis: "Une surprise négative de l'ISM de plus d'un point précède un rebond de l'or dans les 4 h.",
    strategy_id: "event-ism-gold",
    state: "RUNNING",
    outcome: null,
    data_origin: "SIMULATED",
    dataset: "xau-events-sim-v1",
    sealed_holdout: true,
    observations: 64,
    mean_r: null,
    ci_low: null,
    ci_high: null,
    adjusted_p: null,
    started_at: isoMinus(MOCK_NOW, 2_000),
    r_histogram: histogram(13, 0.1),
  },
  {
    experiment_id: "exp-0214",
    title: "Momentum GBPUSD sur H4",
    hypothesis: "Le momentum à 20 périodes prédit le rendement des 3 barres suivantes.",
    strategy_id: "hybrid-trend",
    state: "COMPLETED",
    outcome: "INCONCLUSIVE",
    data_origin: "SIMULATED",
    dataset: "gbpusd-h4-sim-v1",
    sealed_holdout: false,
    observations: 96,
    mean_r: "0.07",
    ci_low: "-0.15",
    ci_high: "0.29",
    adjusted_p: "0.44",
    started_at: isoMinus(MOCK_NOW, 20_000),
    r_histogram: histogram(17, 0.2),
  },
  {
    experiment_id: "exp-0219",
    title: "Agent C : abstention en régime incertain",
    hypothesis: "S'abstenir sous 0,55 de confiance de régime réduit le repli sans réduire le R moyen.",
    strategy_id: "agent-discretionary",
    state: "RUNNING",
    outcome: null,
    data_origin: "SIMULATED",
    dataset: "replay-agent-sim-v1",
    sealed_holdout: false,
    observations: 28,
    mean_r: null,
    ci_low: null,
    ci_high: null,
    adjusted_p: null,
    started_at: isoMinus(MOCK_NOW, 300),
    r_histogram: histogram(21, 0),
  },
];

export const strategies: StrategyView[] = [
  {
    strategy_id: "xau-orb",
    version: "1.3.0",
    title: "Cassure du range d'ouverture sur l'or",
    horizon: "INTRADAY",
    status: "DEMO_ADMITTED",
    status_signed: true,
    last_change_at: "2026-11-01T09:00:00Z",
    experiments: 14,
  },
  {
    strategy_id: "hybrid-meanrev",
    version: "0.4.1",
    title: "Retour à la moyenne filtré par régime",
    horizon: "INTRADAY",
    status: "LAB_CANDIDATE",
    status_signed: false,
    last_change_at: "2026-11-24T10:00:00Z",
    experiments: 6,
  },
  {
    strategy_id: "hybrid-trend",
    version: "0.2.0",
    title: "Suivi de tendance H4",
    horizon: "SWING",
    status: "LAB_CANDIDATE",
    status_signed: false,
    last_change_at: "2026-11-28T15:00:00Z",
    experiments: 3,
  },
  {
    strategy_id: "event-ism-gold",
    version: "0.1.0",
    title: "Réaction de l'or aux surprises ISM",
    horizon: "INTRADAY",
    status: "DRAFT",
    status_signed: false,
    last_change_at: "2026-12-05T11:00:00Z",
    experiments: 1,
  },
  {
    strategy_id: "fx-carry-scalp",
    version: "0.3.0",
    title: "Scalping de portage",
    horizon: "SCALP",
    status: "RETIRED",
    status_signed: true,
    last_change_at: "2026-10-12T08:00:00Z",
    experiments: 9,
  },
];

export const knowledge: KnowledgeView[] = [
  {
    knowledge_id: "K-118",
    statement:
      "Après une surprise macroéconomique négative pour l'USD, l'or rebondit plus souvent en régime de tendance haussière.",
    status: "SUPPORTED",
    confidence: "0.64",
    scope: "XAUUSD, intrajournalier",
    updated_at: isoMinus(MOCK_NOW, 2_100),
    data_origins: ["SIMULATED"],
  },
  {
    knowledge_id: "K-117",
    statement: "Les ranges d'ouverture inférieurs à 0,4 ATR produisent des cassures de faible qualité.",
    status: "SUPPORTED",
    confidence: "0.71",
    scope: "XAU-ORB",
    updated_at: isoMinus(MOCK_NOW, 5_000),
    data_origins: ["SIMULATED"],
  },
  {
    knowledge_id: "K-109",
    statement: "Les excès d'ouverture de Londres sur EURUSD se résorbent avant 11:00 UTC.",
    status: "REFUTED",
    confidence: "0.22",
    scope: "EURUSD, intrajournalier",
    updated_at: isoMinus(MOCK_NOW, 9_000),
    data_origins: ["SIMULATED"],
  },
  {
    knowledge_id: "K-121",
    statement: "Une confiance de régime inférieure à 0,55 dégrade les retournements de l'agent.",
    status: "HYPOTHESIS",
    confidence: "0.40",
    scope: "Trader C",
    updated_at: isoMinus(MOCK_NOW, 60),
    data_origins: ["SIMULATED"],
  },
];

export const exposures: ExposureView[] = [
  {
    exposure_id: "ex-31",
    dataset: "cadrage-ftmo-xau",
    price_source: "ftmo-mt5",
    period: "2023-01 → 2025-12",
    kind: "DECLARED",
    experiments: 0,
  },
  {
    exposure_id: "ex-44",
    dataset: "xau-m5-sim-v3",
    price_source: "sim-generator",
    period: "Simulé, graine 2217",
    kind: "EXPLORATORY",
    experiments: 9,
  },
  {
    exposure_id: "ex-45",
    dataset: "xau-events-sim-v1",
    price_source: "sim-generator",
    period: "Simulé, graine 2218 (scellé)",
    kind: "CONFIRMATORY",
    experiments: 1,
  },
];

export const news: NewsItem[] = [
  {
    item_id: "n-1",
    source_id: "newswire-demo",
    published_at: isoMinus(MOCK_NOW, 6),
    title: "Le dollar recule après un ISM manufacturier décevant",
    summary:
      "L'indice ressort à 47,9 contre 49,2 attendu ; les rendements à deux ans cèdent 6 points de base.",
    symbols: ["XAUUSD", "EURUSD"],
    quarantined: true,
  },
  {
    item_id: "n-2",
    source_id: "central-banks-demo",
    published_at: isoMinus(MOCK_NOW, 34),
    title: "La BoJ maintient sa politique, le yen se raffermit",
    summary: "Communiqué sans changement de taux ; le gouverneur évoque une normalisation graduelle.",
    symbols: ["USDJPY"],
    quarantined: true,
  },
  {
    item_id: "n-3",
    source_id: "newswire-demo",
    published_at: isoMinus(MOCK_NOW, 92),
    title: "La livre soutenue par des salaires plus fermes qu'attendu",
    summary: "La croissance des salaires hors primes accélère à 5,4 % sur un an.",
    symbols: ["GBPUSD", "EURGBP"],
    quarantined: true,
  },
  {
    item_id: "n-4",
    source_id: "research-feed-demo",
    published_at: isoMinus(MOCK_NOW, 240),
    title: "Les banques centrales ont accru leurs achats d'or au troisième trimestre",
    summary: "Synthèse d'un rapport trimestriel ; aucun chiffre n'entre dans une décision sans vérification.",
    symbols: ["XAUUSD"],
    quarantined: true,
  },
  {
    item_id: "n-5",
    source_id: "newswire-demo",
    published_at: isoMinus(MOCK_NOW, 410),
    title: "Le franc suisse stable avant la réunion de la BNS",
    summary: "Les marchés anticipent un statu quo.",
    symbols: ["USDCHF"],
    quarantined: true,
  },
];

export const sources: SourceView[] = [
  {
    source_id: "mt5-calendar",
    name: "Calendrier économique MT5",
    kind: "Calendrier",
    access: "TERMINAL",
    status: "ACTIVE",
    cost_monthly_usd: "0.00",
    rights: {
      automated_collection: true,
      algorithmic_use: true,
      trading_decision: true,
      storage: true,
      send_to_ai_provider: true,
      model_training: false,
    },
    contribution: {
      trading_days: 31,
      delta_net_r_per_decision: "0.04",
      p_value: "0.18",
      recommendation: "KEEP",
    },
  },
  {
    source_id: "newswire-demo",
    name: "Fil d'actualités (fictif)",
    kind: "Actualités",
    access: "API",
    status: "ACTIVE",
    cost_monthly_usd: "29.00",
    rights: {
      automated_collection: true,
      algorithmic_use: true,
      trading_decision: true,
      storage: true,
      send_to_ai_provider: false,
      model_training: false,
    },
    contribution: {
      trading_days: 31,
      delta_net_r_per_decision: "0.01",
      p_value: "0.47",
      recommendation: "WATCH",
    },
  },
  {
    source_id: "central-banks-demo",
    name: "Communiqués des banques centrales",
    kind: "Officiel",
    access: "RSS",
    status: "ACTIVE",
    cost_monthly_usd: "0.00",
    rights: {
      automated_collection: true,
      algorithmic_use: true,
      trading_decision: true,
      storage: true,
      send_to_ai_provider: true,
      model_training: true,
    },
    contribution: null,
  },
  {
    source_id: "research-feed-demo",
    name: "Notes de recherche (fictif)",
    kind: "Recherche",
    access: "API",
    status: "CANDIDATE",
    cost_monthly_usd: "49.00",
    rights: {
      automated_collection: true,
      algorithmic_use: false,
      trading_decision: false,
      storage: true,
      send_to_ai_provider: false,
      model_training: false,
    },
    contribution: null,
  },
];

export const calendar: CalendarItem[] = [
  {
    event_id: "c-1",
    time_utc: isoMinus(MOCK_NOW, 50),
    currency: "USD",
    name: "ISM manufacturier",
    importance: "HIGH",
    actual: "47,9",
    forecast: "49,2",
    previous: "48,7",
  },
  {
    event_id: "c-2",
    time_utc: isoMinus(MOCK_NOW, 0),
    currency: "JPY",
    name: "Conférence du gouverneur de la BoJ",
    importance: "HIGH",
    actual: null,
    forecast: null,
    previous: null,
  },
  {
    event_id: "c-3",
    time_utc: isoMinus(MOCK_NOW, -90),
    currency: "USD",
    name: "Dépenses de construction (m/m)",
    importance: "MODERATE",
    actual: null,
    forecast: "0,2 %",
    previous: "−0,1 %",
  },
  {
    event_id: "c-4",
    time_utc: isoMinus(MOCK_NOW, -1_110),
    currency: "AUD",
    name: "Décision de taux de la RBA",
    importance: "HIGH",
    actual: null,
    forecast: "4,10 %",
    previous: "4,10 %",
  },
  {
    event_id: "c-5",
    time_utc: isoMinus(MOCK_NOW, -1_290),
    currency: "EUR",
    name: "PMI composite (final)",
    importance: "LOW",
    actual: null,
    forecast: "48,1",
    previous: "48,1",
  },
];

export const regimes: RegimeView[] = [
  {
    symbol: "XAUUSD",
    regime: "Tendance haussière",
    confidence: "0.71",
    valid_until: isoMinus(MOCK_NOW, -30),
    data_origin: "SIMULATED",
  },
  {
    symbol: "EURUSD",
    regime: "Range",
    confidence: "0.58",
    valid_until: isoMinus(MOCK_NOW, -30),
    data_origin: "SIMULATED",
  },
  {
    symbol: "USDJPY",
    regime: "Incertain",
    confidence: "0.43",
    valid_until: isoMinus(MOCK_NOW, -30),
    data_origin: "SIMULATED",
  },
  {
    symbol: "GBPUSD",
    regime: "Tendance haussière",
    confidence: "0.55",
    valid_until: isoMinus(MOCK_NOW, -30),
    data_origin: "SIMULATED",
  },
];

export const models: ModelView[] = [
  {
    model_ref: "claude-opus-5-5",
    provider: "anthropic",
    kind: "LLM",
    status: "ACTIVE",
    roles: ["TRADER", "ANALYST"],
    monthly_budget_usd: "25.00",
    consumed_usd: "14.86",
    calls: 126,
    secret_ref: "anthropic.trader",
  },
  {
    model_ref: "claude-haiku-5-5",
    provider: "anthropic",
    kind: "LLM",
    status: "ACTIVE",
    roles: ["NEWS_TRIAGE"],
    monthly_budget_usd: "5.00",
    consumed_usd: "2.31",
    calls: 1_840,
    secret_ref: "anthropic.triage",
  },
  {
    model_ref: "local-qwen-14b",
    provider: "local",
    kind: "LLM",
    status: "SHADOW",
    roles: ["ANALYST"],
    monthly_budget_usd: "0.00",
    consumed_usd: "0.00",
    calls: 126,
    secret_ref: null,
  },
  {
    model_ref: "classifier-gbm-v4",
    provider: "internal",
    kind: "ML",
    status: "ACTIVE",
    roles: ["SIGNAL"],
    monthly_budget_usd: "0.00",
    consumed_usd: "0.00",
    calls: 2_210,
    secret_ref: null,
  },
  {
    model_ref: "regime-hmm-v2.3",
    provider: "internal",
    kind: "STATISTICAL",
    status: "ACTIVE",
    roles: ["REGIME"],
    monthly_budget_usd: "0.00",
    consumed_usd: "0.00",
    calls: 744,
    secret_ref: null,
  },
];

export const costLines: CostLine[] = [
  { line: "Capital de trading (référence)", month: "300.00", cumulative: "300.00", kind: "capital" },
  { line: "Profits de trading", month: "48.20", cumulative: "61.75", kind: "income" },
  { line: "Pertes de trading", month: "-46.63", cumulative: "-58.92", kind: "expense" },
  { line: "Abonnements (données, sources)", month: "-29.00", cumulative: "-58.00", kind: "expense" },
  { line: "Modèles d'IA", month: "-17.17", cumulative: "-31.40", kind: "expense" },
  { line: "Infrastructure", month: "-41.00", cumulative: "-82.00", kind: "expense" },
  { line: "Résultat net du projet", month: "-85.60", cumulative: "-168.57", kind: "net" },
  { line: "Dépôts supplémentaires (déclarés)", month: "0.00", cumulative: "0.00", kind: "flow" },
  { line: "Retraits (déclarés)", month: "0.00", cumulative: "0.00", kind: "flow" },
];

export const subscriptions: SubscriptionView[] = [
  {
    name: "VPS Windows (4 vCPU, 8 Go)",
    category: "Infrastructure",
    monthly_usd: "34.00",
    renews_at: "2026-12-18T00:00:00Z",
    value_note: "Indispensable",
  },
  {
    name: "Sauvegardes chiffrées hors site",
    category: "Infrastructure",
    monthly_usd: "7.00",
    renews_at: "2026-12-11T00:00:00Z",
    value_note: "Indispensable",
  },
  {
    name: "Fil d'actualités (fictif)",
    category: "Données",
    monthly_usd: "29.00",
    renews_at: "2026-12-21T00:00:00Z",
    value_note: "Apport non démontré (p = 0,47) : à surveiller",
  },
];

export const limitUsage: LimitUsage[] = [
  { trader: "trader-a", limit: "Risque ouvert total", used: "1.96", max: "3.00", unit: "%" },
  { trader: "trader-b", limit: "Risque ouvert total", used: "2.88", max: "3.00", unit: "%" },
  { trader: "trader-c", limit: "Risque ouvert total", used: "1.96", max: "3.00", unit: "%" },
  { trader: "trader-a", limit: "Trades du jour", used: "2", max: "10", unit: "" },
  { trader: "trader-b", limit: "Trades du jour", used: "4", max: "10", unit: "" },
  { trader: "trader-c", limit: "Trades du jour", used: "7", max: "10", unit: "" },
  { trader: "trader-a", limit: "Marge utilisée", used: "8.4", max: "50.0", unit: "%" },
  { trader: "trader-b", limit: "Marge utilisée", used: "11.2", max: "50.0", unit: "%" },
  { trader: "trader-c", limit: "Marge utilisée", used: "6.9", max: "50.0", unit: "%" },
];

export const incidents: IncidentView[] = [
  {
    incident_id: "INC-007",
    severity: "WARNING",
    title: "Battement du gardien en retard (xm-demo-c)",
    opened_at: isoMinus(MOCK_NOW, 18),
    resolved_at: null,
    summary: "Retard de 42 s ; aucune position sans stop serveur ; surveillance renforcée.",
  },
  {
    incident_id: "INC-006",
    severity: "CRITICAL",
    title: "Issue incertaine d'un ordre (d-1032)",
    opened_at: isoMinus(MOCK_NOW, 311),
    resolved_at: isoMinus(MOCK_NOW, 305),
    summary: "Délai de réponse du terminal ; réconciliation par l'historique des transactions, aucun renvoi.",
  },
  {
    incident_id: "INC-005",
    severity: "INFO",
    title: "Point de contrôle hors site en retard",
    opened_at: isoMinus(MOCK_NOW, 3_000),
    resolved_at: isoMinus(MOCK_NOW, 2_940),
    summary: "Support hors site absent lors de la sauvegarde ; copie faite au branchement suivant.",
  },
];

export const mandates: MandateView[] = traders.map((t) => ({
  mandate_id: t.mandate_id,
  version: 3,
  trader: t.id,
  account_ref: t.account_ref,
  mode: "DEMO",
  valid_from: "2026-11-02T00:00:00Z",
  valid_until: "2027-05-01T00:00:00Z",
  risk_per_trade: "0.02",
  max_positions: 2,
  max_trades_per_day: 10,
  capital_floor: "10.00",
  loss_budget: "100.00",
  signed_by: "owner-2026",
  signed_at: "2026-11-01T18:20:00Z",
}));

export const mandateDrafts: MandateDraft[] = [
  {
    draft_id: "dr-12",
    title: "Filtre de confiance du régime (trader C)",
    origin: "Conversation avec le trader IA, 07/12 14:29 UTC",
    created_at: isoMinus(MOCK_NOW, 1),
    changes: [{ field: "Confiance minimale du régime (retournements)", current: "aucune", proposed: "0,55" }],
  },
];

const ACTORS = ["tia_control", "tia_gateway", "tia_agent", "tia_lab", "tia_ops", "owner"];
const AUDIT_ACTIONS: [AuditEvent["category"], string][] = [
  ["ORDER", "intent.published"],
  ["RISK", "risk.decided"],
  ["COMPLIANCE", "compliance.decided"],
  ["ORDER", "command.signed"],
  ["ORDER", "execution.reported"],
  ["LAB", "experiment.completed"],
  ["SYSTEM", "checkpoint.written"],
  ["DATA", "db.verified"],
  ["MODEL", "model.called"],
];

function hex(rnd: () => number, length: number): string {
  let out = "";
  for (let i = 0; i < length; i++) out += Math.floor(rnd() * 16).toString(16);
  return out;
}

export function auditEvents(count = 5_000): AuditEvent[] {
  const rnd = seeded(4242);
  const out: AuditEvent[] = [];
  let prev = "0".repeat(64);
  // Generated from the oldest event to the newest so that each event cites the hash of its predecessor.
  for (let i = count - 1; i >= 0; i--) {
    const [category, action] = AUDIT_ACTIONS[Math.floor(rnd() * AUDIT_ACTIONS.length)] ?? [
      "SYSTEM",
      "db.verified",
    ];
    const hash = hex(rnd, 64);
    out.push({
      seq: count - i,
      event_id: `0193f2a1-${hex(rnd, 4)}-7${hex(rnd, 3)}-8${hex(rnd, 3)}-${hex(rnd, 12)}`,
      occurred_at: isoMinus(MOCK_NOW, i * 3),
      actor: ACTORS[Math.floor(rnd() * ACTORS.length)] ?? "tia_ops",
      category,
      action,
      subject_id: `d-${1042 - (i % 40)}`,
      prev_hash: prev,
      hash,
    });
    prev = hash;
  }
  return out.reverse();
}
