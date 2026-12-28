/**
 * Écrans du MVP, phase 1 : Simulation, Résultats exploratoires, Incidents. Lecture seule.
 * Rules:
 * - no input, form, select or action button: the screens show states, they change nothing;
 * - every block shows its provenance (`[data-provenance]`): « simulé », « historique externe », « mesure XM démo »
 *   or « provenance inconnue »; an inherited one says so; « transaction exécutée sur XM (démo) » only for a filled
 *   XM demo execution whose broker returned a ticket (a boolean, never its value);
 * - an unread amount is « non lu », an unknown count « inconnu »: never zero;
 * - `NOT_DEPLOYED` says the reading is not deployed; a failed read shows no earlier value (`ApiPanel`);
 * - mock mode makes no request and marks its fixed examples « maquette ».
 */
import type { UseQueryResult } from "@tanstack/react-query";
import type { ReactElement, ReactNode } from "react";
import type {
  AuditEntryView,
  Availability,
  DurableBlockView,
  ExecutionStepView,
  ExploratoryResultView,
  FailedRuleView,
  LostSessionView,
  ObservationResponse,
  ProvenanceView,
  RefusalView,
  RiskResponse,
  SimulatedPositionView,
  SimulationChainView,
  ViewOrigin,
} from "@/api/generated";
import {
  useApiExploratoryResults,
  useApiIncidents,
  useApiObservation,
  useApiRisk,
  useApiSimulationChain,
} from "@/api/hooks";
import { Tag } from "@/components/Badges";
import { ControlChain } from "@/components/ControlChain";
import { Exact, Time } from "@/components/Figures";
import { KeyValues, PageHeader, Panel } from "@/components/Panel";
import { ScrollRegion } from "@/components/ScrollRegion";
import { useDataSource } from "@/data/hooks";
import type { ControlChain as DomainChain, StationState } from "@/domain/types";
import { useI18n } from "@/i18n";
import type { Messages } from "@/i18n/fr";
import {
  MOCK_AUDIT,
  MOCK_BLOCKS,
  MOCK_CHAINS,
  MOCK_POSITIONS,
  MOCK_REFUSALS,
  MOCK_RESULTS,
} from "@/mocks/mvp";
import { CycleSummary } from "./CycleSummary";
import { ApiPanel } from "./HealthOverview";
import { ServiceSessionsPanel } from "./ServiceSessionsPanel";
import s from "./screens.module.css";
import { SimulationStopNote, stopNotRead } from "./simulationStop";
import { StopDoubtNote, StopLevel, shownLevel, stopBeatItems } from "./stopReading";

// --- provenance -----------------------------------------------------------------------------------------------

function executedOnXm(execution: ExecutionStepView): boolean {
  return (
    execution.provenance.origin === "XM_DEMO" &&
    execution.broker_ticket_present === true &&
    (execution.status === "FILLED" || execution.status === "PARTIALLY_FILLED")
  );
}

function provenanceText(p: ProvenanceView, m: Messages, executed = false): string {
  if (executed) return m.mvp.executedOnXm;
  const base = m.mvp.origin[p.origin];
  return p.basis === "INTENT" ? m.mvp.inherited(base) : base;
}

function Provenance({ value, executed = false }: { value: ProvenanceView; executed?: boolean }) {
  const { m } = useI18n();
  const tone = value.origin === "UNKNOWN" ? "muted" : value.origin === "XM_DEMO" ? "accent" : "neutral";
  return (
    <span data-provenance="">
      <Tag tone={tone}>{provenanceText(value, m, executed)}</Tag>
    </span>
  );
}

function OriginList({ origins }: { origins: ViewOrigin[] }) {
  const { m } = useI18n();
  return <>{origins.map((o) => m.mvp.origin[o]).join(", ")}</>;
}

function Unread() {
  const { m } = useI18n();
  return <span className="faint">{m.mvp.unread}</span>;
}

/** A decimal string is printed with every digit in the locale format; an integer as is; null is « non lu ». */
function Value({ value }: { value: string | number | null }) {
  if (value === null) return <Unread />;
  return typeof value === "string" ? <Exact value={value} /> : <span className="num">{value}</span>;
}

/** An amount of the simulation says so next to its figure; an unread one stays « non lu ». */
function Amount({ value, provenance }: { value: string | null; provenance: ProvenanceView }) {
  const { m } = useI18n();
  if (value === null) return <Unread />;
  return (
    <>
      <Exact value={value} />
      {provenance.origin === "SIMULATED" ? (
        <span className="faint"> {m.mvp.simulation.amountMark}</span>
      ) : null}
    </>
  );
}

function WideTable({ caption, children }: { caption: string; children: ReactNode }) {
  const { m } = useI18n();
  return (
    <ScrollRegion label={m.mvp.scrollTable(caption)}>
      <table className={s.metricTable}>
        <caption className="visually-hidden">{caption}</caption>
        {children}
      </table>
    </ScrollRegion>
  );
}

function Rules({ rules }: { rules: FailedRuleView[] | null }) {
  const { m } = useI18n();
  if (rules === null) return <span className="faint">{m.mvp.simulation.rulesUnread}</span>;
  if (rules.length === 0) return <span className="faint">{m.mvp.simulation.noRule}</span>;
  return <span className="mono">{rules.map((r) => r.rule_id).join(", ")}</span>;
}

function NotRead({ availability }: { availability: Availability }) {
  const { m } = useI18n();
  return (
    <p className={s.note}>
      {availability === "NOT_DEPLOYED" ? m.mvp.notDeployed : m.health.availability[availability]}
    </p>
  );
}

function MockNote() {
  const { m } = useI18n();
  return <p className={s.note}>{m.mvp.mock}</p>;
}

// --- Simulation -----------------------------------------------------------------------------------------------

/** A recorded refusal by the Risk Engine, named: a state added later must not read as a refusal. */
function refusedByRisk({ risk }: SimulationChainView): boolean {
  return risk?.status === "REJECTED";
}

/** Only a recorded refusal upstream establishes that a later step was not reached; an absent row does not. */
function stoppedByRefusal(c: SimulationChainView): boolean {
  return refusedByRisk(c) || c.compliance?.status === "REJECTED";
}

/**
 * What the latest written outcome establishes. Cancelled, expired and failed are states of a command that executed
 * nothing; a filled volume or price next to one of them contradicts it, so nothing is claimed.
 */
function executionState(c: SimulationChainView): StationState {
  const { command, execution } = c;
  if (execution === null) return command === null && stoppedByRefusal(c) ? "skipped" : "unknown";
  switch (execution.status) {
    case null:
      return "unknown";
    case "FILLED":
    case "PARTIALLY_FILLED":
      return "passed";
    case "REJECTED":
      return "refused";
    case "CANCELLED":
    case "EXPIRED":
    case "FAILED":
      return execution.fill_price === null && execution.filled_volume_lots === null
        ? "not_executed"
        : "unknown";
    case "UNKNOWN":
      return "uncertain";
    default:
      return "pending";
  }
}

function stationStates(c: SimulationChainView): DomainChain {
  const risk: StationState =
    c.risk === null
      ? "unknown"
      : c.risk.status === "APPROVED"
        ? "passed"
        : c.risk.status === "REDUCED"
          ? "reduced"
          : "refused";
  const compliance: StationState =
    c.compliance === null
      ? refusedByRisk(c)
        ? "skipped"
        : "unknown"
      : c.compliance.status === "ALLOWED"
        ? "passed"
        : c.compliance.status === "DELAYED"
          ? "pending"
          : "refused";
  // An unread signature (null) is not « unsigned »: the command was issued.
  const command: StationState =
    c.command === null
      ? stoppedByRefusal(c)
        ? "skipped"
        : "unknown"
      : c.command.signed === false
        ? "pending"
        : "passed";
  return { intent: "passed", risk, compliance, command, execution: executionState(c) };
}

/** An outcome that is not settled stands out; a null state is unknown, never « not sent ». */
function Outcome({ status }: { status: ExecutionStepView["status"] }) {
  const { m } = useI18n();
  if (status === null) return <Tag tone="warning">{m.mvp.unknownMasc}</Tag>;
  const label = m.mvp.simulation.execution[status];
  return status === "SENDING" || status === "UNKNOWN" ? <Tag tone="warning">{label}</Tag> : <>{label}</>;
}

function Step({
  name,
  title,
  reached,
  provenance,
  missing,
  children,
}: {
  name: string;
  title: string;
  reached: boolean;
  provenance?: ReactNode;
  missing?: string; // said instead of « non atteint » when the step is absent for another reason
  children?: ReactNode;
}) {
  const { m } = useI18n();
  return (
    <div data-step={name} className={s.healthAccount}>
      <header className={s.healthAccountHead}>
        <h4 className={s.listTitle}>{title}</h4>
        {reached ? provenance : null}
      </header>
      {reached ? children : <p className="faint">{missing ?? m.mvp.simulation.notReached}</p>}
    </div>
  );
}

function ChainCard({ chain }: { chain: SimulationChainView }) {
  const { m } = useI18n();
  const t = m.mvp.simulation;
  const { intent, risk, compliance, command, execution } = chain;
  // « Approved » never reads as « executed »: with both decisions in favour and no command, the card says so.
  const approvedWithoutCommand =
    command === null &&
    (risk?.status === "APPROVED" || risk?.status === "REDUCED") &&
    compliance?.status === "ALLOWED";
  // Without a refusal upstream, an absent step is « not established » rather than the default « not reached ».
  const absent = stoppedByRefusal(chain) ? undefined : t.notEstablished;
  return (
    <article data-chain={intent.intent_id} aria-label={`${t.step.intent} ${intent.symbol}`}>
      <ControlChain chain={stationStates(chain)} compact />
      <div className={s.healthAccounts}>
        <Step
          name="intent"
          title={t.step.intent}
          reached
          provenance={<Provenance value={intent.provenance} />}
        >
          <KeyValues
            items={[
              { label: t.symbol, value: <span className="mono">{intent.symbol}</span> },
              { label: t.sideLabel, value: t.side[intent.side] },
              { label: t.strategy, value: <span className="mono">{intent.strategy_id}</span> },
              { label: t.at, value: <Time at={intent.created_at} seconds /> },
            ]}
          />
        </Step>
        <Step
          name="risk"
          title={t.step.risk}
          reached={risk !== null}
          missing={t.noDecision}
          provenance={risk ? <Provenance value={risk.provenance} /> : null}
        >
          {risk ? (
            <KeyValues
              items={[
                { label: t.decision, value: t.status[risk.status] },
                { label: t.rules, value: <Rules rules={risk.failed_rules} /> },
                { label: t.volume, value: <Value value={risk.volume_lots} /> },
                {
                  label: t.riskAmount,
                  value: <Amount value={risk.risk_amount} provenance={risk.provenance} />,
                },
                {
                  label: t.margin,
                  value: <Amount value={risk.margin_required} provenance={risk.provenance} />,
                },
                {
                  label: t.equity,
                  value: <Amount value={risk.ledger_equity_before} provenance={risk.provenance} />,
                },
              ]}
            />
          ) : null}
        </Step>
        <Step
          name="compliance"
          title={t.step.compliance}
          reached={compliance !== null}
          missing={refusedByRisk(chain) ? undefined : t.notEstablished}
          provenance={compliance ? <Provenance value={compliance.provenance} /> : null}
        >
          {compliance ? (
            <KeyValues
              items={[
                { label: t.decision, value: t.status[compliance.status] },
                { label: t.rules, value: <Rules rules={compliance.failed_rules} /> },
                {
                  label: t.notBefore,
                  value: compliance.not_before ? <Time at={compliance.not_before} seconds /> : "—",
                },
              ]}
            />
          ) : null}
        </Step>
        <Step
          name="command"
          title={t.step.command}
          reached={command !== null}
          missing={approvedWithoutCommand ? t.approvedNoCommand : absent}
          provenance={command ? <Provenance value={command.provenance} /> : null}
        >
          {command ? (
            <KeyValues
              items={[
                {
                  label: t.step.command,
                  value: command.signed === null ? <Unread /> : command.signed ? t.signed : t.unsigned,
                },
                { label: t.expires, value: <Time at={command.expires_at} seconds /> },
              ]}
            />
          ) : null}
        </Step>
        <Step
          name="execution"
          title={t.step.execution}
          reached={execution !== null}
          missing={command ? t.noOutcome : absent}
          provenance={
            execution ? <Provenance value={execution.provenance} executed={executedOnXm(execution)} /> : null
          }
        >
          {execution ? (
            <KeyValues
              items={[
                { label: t.statusLabel, value: <Outcome status={execution.status} /> },
                { label: t.fill, value: <Value value={execution.fill_price} /> },
                { label: t.filled, value: <Value value={execution.filled_volume_lots} /> },
                { label: t.slippage, value: <Value value={execution.slippage_points} /> },
                { label: t.retcode, value: <Value value={execution.broker_retcode} /> },
                {
                  label: t.brokerTicket,
                  value:
                    execution.broker_ticket_present === "UNREAD" ? (
                      <Unread />
                    ) : execution.broker_ticket_present ? (
                      t.ticketPresent
                    ) : (
                      t.ticketAbsent
                    ),
                },
              ]}
            />
          ) : null}
        </Step>
      </div>
    </article>
  );
}

/** A position lost with its session, or not confirmed, stands out: it is neither open nor closed. */
function PositionStatus({ status }: { status: SimulatedPositionView["status"] }) {
  const { m } = useI18n();
  if (status === null) return <Tag tone="warning">{m.mvp.unknownMasc}</Tag>;
  const label = m.mvp.simulation.positionStatus[status];
  return status === "LOST" || status === "UNCONFIRMED" ? <Tag tone="warning">{label}</Tag> : <>{label}</>;
}

/** « — » says an open position only; a position with no written closing says so; unread stays « non lu ». */
function ClosedAt({ position }: { position: SimulatedPositionView }): ReactElement {
  const { m } = useI18n();
  const { status, closed_at } = position;
  switch (status) {
    case null:
      return <Unread />;
    case "OPEN":
      return <span className="faint">—</span>;
    case "CLOSED":
      return closed_at === null ? <Unread /> : <Time at={closed_at} seconds />;
    case "LOST":
    case "UNCONFIRMED":
      return <span className="faint">{m.mvp.simulation.noClosing}</span>;
  }
}

/** What may be lost with a session: a minimum and its date, never zero, never « no position ». */
function LostSessions({ sessions }: { sessions: LostSessionView[] | null }) {
  const { m } = useI18n();
  const t = m.mvp.simulation.lost;
  if (!sessions) return <p className={s.note}>{t.unverified}</p>;
  return (
    <>
      {sessions.map((x) => (
        <div key={x.session_ref} data-lost-session={x.session_ref}>
          <p className={s.note}>
            {x.standing === "UNCONFIRMED"
              ? t.unconfirmed(x.session_ref, x.positions_at_least)
              : x.positions_at_least === null
                ? t.unknown(x.session_ref)
                : t.atLeast(x.session_ref, x.positions_at_least)}
          </p>
          {x.unsettled_openings > 0 ? <p className={s.note}>{t.unsettled(x.unsettled_openings)}</p> : null}
          {x.unrecorded_fills > 0 ? <p className={s.note}>{t.unrecorded(x.unrecorded_fills)}</p> : null}
          {x.reading_mismatch ? <p className={s.note}>{t.mismatch}</p> : null}
          <p className={s.note}>
            {t.lastReading}{" "}
            {x.last_reading_at === null ? <Unread /> : <Time at={x.last_reading_at} seconds />}
          </p>
          <Provenance value={{ origin: "SIMULATED", basis: "OWN" }} />
        </div>
      ))}
    </>
  );
}

function PositionsTable({ positions }: { positions: SimulatedPositionView[] }) {
  const { m } = useI18n();
  const t = m.mvp.simulation;
  if (positions.length === 0) return <p className={s.note}>{t.noPosition}</p>;
  return (
    <WideTable caption={t.positions}>
      <thead>
        <tr>
          <th scope="col">{t.symbol}</th>
          <th scope="col">{t.sideLabel}</th>
          <th scope="col">{t.statusLabel}</th>
          <th scope="col">{t.opened}</th>
          <th scope="col">{t.closed}</th>
          <th scope="col">{t.volume}</th>
          <th scope="col">{t.entry}</th>
          <th scope="col">{t.exit}</th>
          <th scope="col">{t.r}</th>
          <th scope="col">
            {t.net} <span className="faint">({t.netScope})</span>
          </th>
          <th scope="col">{m.mvp.provenance}</th>
        </tr>
      </thead>
      <tbody>
        {positions.map((p) => (
          <tr key={p.trade_id} data-position={p.trade_id}>
            <th scope="row" className="mono">
              {p.symbol ?? <Unread />}
            </th>
            <td>{p.side === null ? <Unread /> : t.side[p.side]}</td>
            <td>
              <PositionStatus status={p.status} />
            </td>
            <td>{p.opened_at === null ? <Unread /> : <Time at={p.opened_at} />}</td>
            <td data-field="closed">
              <ClosedAt position={p} />
            </td>
            <td>
              <Value value={p.volume_lots} />
            </td>
            <td>
              <Value value={p.entry_price} />
            </td>
            <td>
              <Value value={p.exit_price} />
            </td>
            <td>
              <Value value={p.r_multiple} />
            </td>
            <td>
              {p.status === null ? (
                <span className="faint">{m.mvp.unknownMasc}</span>
              ) : (
                <Amount value={p.net_profit} provenance={p.provenance} />
              )}
            </td>
            <td>
              <Provenance value={p.provenance} />
            </td>
          </tr>
        ))}
      </tbody>
    </WideTable>
  );
}

function SimulationBody({
  availability,
  chains,
  positions,
  lost,
}: {
  availability: Availability;
  chains: SimulationChainView[];
  positions: SimulatedPositionView[];
  lost: LostSessionView[] | null;
}) {
  const { m } = useI18n();
  const t = m.mvp.simulation;
  if (availability !== "AVAILABLE") return <NotRead availability={availability} />;
  // « No position » is said only when nothing may have been lost or left unconfirmed.
  const doubt = !lost || lost.length > 0;
  return (
    <>
      <h3 className={s.listTitle}>{t.chains}</h3>
      {chains.length === 0 ? <p className={s.note}>{t.noChain}</p> : null}
      {chains.map((c) => (
        <ChainCard key={c.intent.intent_id} chain={c} />
      ))}
      <h3 className={s.listTitle}>{t.positions}</h3>
      <LostSessions sessions={lost} />
      {doubt && positions.length === 0 ? null : <PositionsTable positions={positions} />}
    </>
  );
}

export function SimulationScreen() {
  const { m } = useI18n();
  const { info } = useDataSource();
  const t = m.mvp.simulation;
  return (
    <>
      <PageHeader title={t.title} />
      <p className={s.note}>{t.intro}</p>
      {info.mock ? (
        <MockSimulation />
      ) : (
        <>
          <CycleSummary />
          <OperationalSimulation />
          <ServiceSessionsPanel />
        </>
      )}
    </>
  );
}

function MockSimulation() {
  const { m } = useI18n();
  return (
    <>
      <MockNote />
      <Panel title={m.mvp.simulation.panel} id="simulation-chain">
        <SimulationBody availability="AVAILABLE" chains={MOCK_CHAINS} positions={MOCK_POSITIONS} lost={[]} />
      </Panel>
    </>
  );
}

function OperationalSimulation() {
  const { m } = useI18n();
  const query = useApiSimulationChain();
  return (
    <ApiPanel title={m.mvp.simulation.panel} query={query} id="simulation-chain">
      {(data) => (
        <>
          <KeyValues
            items={[
              {
                label: m.mvp.simulation.environment,
                value:
                  data.meta.environment === null ? (
                    <span className="faint">{m.mvp.unknownMasc}</span>
                  ) : (
                    m.health.environmentKind[data.meta.environment]
                  ),
              },
            ]}
          />
          {data.meta.database === "UNAVAILABLE" ? (
            <p className={s.note}>{m.mvp.simulation.databaseDown}</p>
          ) : null}
          <SimulationBody
            availability={data.availability}
            chains={data.chains}
            positions={data.positions}
            lost={data.lost_sessions}
          />
        </>
      )}
    </ApiPanel>
  );
}

// --- Résultats exploratoires ----------------------------------------------------------------------------------

function ResultsTable({ results }: { results: ExploratoryResultView[] }) {
  const { m } = useI18n();
  const t = m.mvp.exploratory;
  if (results.length === 0) return <p className={s.note}>{t.noResult}</p>;
  return (
    <WideTable caption={t.caption}>
      <thead>
        <tr>
          <th scope="col">{t.result}</th>
          <th scope="col">{t.status}</th>
          <th scope="col">{t.decision}</th>
          <th scope="col">{t.observations}</th>
          <th scope="col">{t.depth}</th>
          <th scope="col">{t.trades}</th>
          <th scope="col">{t.origins}</th>
          <th scope="col">{m.mvp.provenance}</th>
          <th scope="col">{t.admissibility}</th>
        </tr>
      </thead>
      <tbody>
        {results.map((r) => (
          <tr key={r.result_id} data-result={r.result_id}>
            <th scope="row">
              <Time at={r.completed_at} />
            </th>
            <td>{t.statusLabel[r.status]}</td>
            <td>{t.decisionLabel[r.decision]}</td>
            <td className="num">
              {r.n_observations} {t.unit[r.n_unit]}
            </td>
            <td data-field="depth">
              {r.depth_trading_days === null ? (
                <span className="faint">{m.mvp.unknownFem}</span>
              ) : (
                t.depthValue(r.depth_trading_days)
              )}
            </td>
            <td data-field="trades">
              {r.trade_count === null ? (
                <span className="faint">{m.mvp.unknownMasc}</span>
              ) : (
                <span className="num">{r.trade_count}</span>
              )}
            </td>
            <td data-field="origins">
              <OriginList origins={r.data_origins} />
            </td>
            <td data-field="provenance">
              <Provenance value={r.provenance} />
            </td>
            <td data-field="admissibility">
              <Tag tone="warning">{t.notAdmissible}</Tag>
            </td>
          </tr>
        ))}
      </tbody>
    </WideTable>
  );
}

export function ExploratoryResultsScreen() {
  const { m } = useI18n();
  const { info } = useDataSource();
  const t = m.mvp.exploratory;
  return (
    <>
      <PageHeader title={t.title} />
      <p className={s.note}>{t.intro}</p>
      {info.mock ? <MockExploratory /> : <OperationalExploratory />}
    </>
  );
}

function MockExploratory() {
  const { m } = useI18n();
  return (
    <>
      <MockNote />
      <Panel title={m.mvp.exploratory.panel} id="exploratory-results">
        <ResultsTable results={MOCK_RESULTS} />
      </Panel>
    </>
  );
}

function OperationalExploratory() {
  const { m } = useI18n();
  const query = useApiExploratoryResults();
  return (
    <ApiPanel title={m.mvp.exploratory.panel} query={query} id="exploratory-results">
      {(data) => (
        <>
          <p className={s.note}>{data.note}</p>
          {data.availability === "AVAILABLE" ? (
            <ResultsTable results={data.results} />
          ) : (
            <NotRead availability={data.availability} />
          )}
        </>
      )}
    </ApiPanel>
  );
}

// --- Incidents ------------------------------------------------------------------------------------------------

function SubSection({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return (
    <section aria-labelledby={`${id}-title`}>
      <h3 className={s.listTitle} id={`${id}-title`}>
        {title}
      </h3>
      {children}
    </section>
  );
}

function BlocksTable({ blocks }: { blocks: DurableBlockView[] }) {
  const { m } = useI18n();
  const t = m.mvp.incidents;
  if (blocks.length === 0) return <p className={s.note}>{t.noRow}</p>;
  return (
    <WideTable caption={t.blocks}>
      <thead>
        <tr>
          <th scope="col">{t.account}</th>
          <th scope="col">{t.kind}</th>
          <th scope="col">{t.posed}</th>
          <th scope="col">{t.readings}</th>
          <th scope="col">{m.mvp.provenance}</th>
        </tr>
      </thead>
      <tbody>
        {blocks.map((b) => (
          <tr key={`${b.account_ref}-${b.first_seq}-${b.kind}`} data-block="">
            <th scope="row" className="mono">
              {b.account_ref}
            </th>
            <td>
              <span>{t.blockKind[b.kind]}</span>
            </td>
            <td>
              <Time at={b.posed_at} />
            </td>
            <td className="num">
              {b.first_seq}–{b.last_seq}
            </td>
            <td>
              <Provenance value={b.provenance} />
            </td>
          </tr>
        ))}
      </tbody>
    </WideTable>
  );
}

function RefusalsTable({ refusals }: { refusals: RefusalView[] }) {
  const { m } = useI18n();
  const t = m.mvp.incidents;
  if (refusals.length === 0) return <p className={s.note}>{t.noRow}</p>;
  return (
    <WideTable caption={t.refusals}>
      <thead>
        <tr>
          <th scope="col">{t.decided}</th>
          <th scope="col">{t.kind}</th>
          <th scope="col">{t.rule}</th>
          <th scope="col">{m.mvp.provenance}</th>
        </tr>
      </thead>
      <tbody>
        {refusals.map((r) => (
          <tr key={`${r.intent_id}-${r.engine}-${r.decided_at}`} data-refusal="">
            <th scope="row">
              <Time at={r.decided_at} />
            </th>
            <td>{t.engine[r.engine]}</td>
            <td>
              <Rules rules={r.failed_rules} />
            </td>
            <td>
              <Provenance value={r.provenance} />
            </td>
          </tr>
        ))}
      </tbody>
    </WideTable>
  );
}

function AuditTable({ audit }: { audit: AuditEntryView[] }) {
  const { m } = useI18n();
  const t = m.mvp.incidents;
  if (audit.length === 0) return <p className={s.note}>{t.noRow}</p>;
  return (
    <WideTable caption={t.audit}>
      <thead>
        <tr>
          <th scope="col">{t.seq}</th>
          <th scope="col">{t.occurred}</th>
          <th scope="col">{t.actor}</th>
          <th scope="col">{t.category}</th>
          <th scope="col">{t.action}</th>
          <th scope="col">{t.subject}</th>
          <th scope="col">{m.mvp.provenance}</th>
        </tr>
      </thead>
      <tbody>
        {audit.map((e) => (
          <tr key={e.seq} data-audit="">
            <th scope="row" className="num">
              {e.seq}
            </th>
            <td>
              <Time at={e.occurred_at} seconds />
            </td>
            <td className="mono">{e.actor}</td>
            <td className="mono">{e.category}</td>
            <td className="mono">{e.action}</td>
            <td className="mono">{e.subject_id ?? "—"}</td>
            <td>
              <Provenance value={e.provenance} />
            </td>
          </tr>
        ))}
      </tbody>
    </WideTable>
  );
}

/** « No row » is never said while the audit counts a refusal, or while nothing tells how many there are. */
function Refusals({ rows, unrecorded, lost }: RefusalsProps) {
  const { m } = useI18n();
  const t = m.mvp.incidents;
  return (
    <>
      {rows.length > 0 || unrecorded === 0 || unrecorded === undefined ? (
        <RefusalsTable refusals={rows} />
      ) : null}
      {unrecorded === null ? <p className={s.note}>{t.unrecordedUnknown}</p> : null}
      {unrecorded ? (
        <p className={s.note}>{lost ? t.unrecordedWithLost(unrecorded) : t.unrecorded(unrecorded)}</p>
      ) : null}
      {lost ? <p className={s.note}>{t.lost(lost)}</p> : null}
      {typeof unrecorded === "number" && lost === null ? <p className={s.note}>{t.lostUnavailable}</p> : null}
      {unrecorded !== undefined ? <p className={s.note}>{t.notJudged}</p> : null}
    </>
  );
}

interface RefusalsProps {
  rows: RefusalView[];
  unrecorded?: number | null;
  /** Intentions perdues comprises dans ``unrecorded`` ; ``null`` : comptage indisponible. */
  lost?: number | null;
}

function IncidentSections({
  blocks,
  refusals,
  audit,
}: {
  blocks: { availability: Availability; rows: DurableBlockView[]; missing?: string };
  refusals: { availability: Availability } & RefusalsProps;
  audit: { availability: Availability; rows: AuditEntryView[] };
}) {
  const { m } = useI18n();
  const t = m.mvp.incidents;
  return (
    <>
      <SubSection id="incidents-blocks" title={t.blocks}>
        {blocks.availability === "AVAILABLE" ? (
          <BlocksTable blocks={blocks.rows} />
        ) : blocks.missing ? (
          <p className={s.note}>{blocks.missing}</p>
        ) : (
          <NotRead availability={blocks.availability} />
        )}
      </SubSection>
      <SubSection id="incidents-refusals" title={t.refusals}>
        {refusals.availability === "AVAILABLE" ? (
          <Refusals rows={refusals.rows} unrecorded={refusals.unrecorded} lost={refusals.lost} />
        ) : (
          <NotRead availability={refusals.availability} />
        )}
      </SubSection>
      <SubSection id="incidents-audit" title={t.audit}>
        {audit.availability === "AVAILABLE" ? (
          <AuditTable audit={audit.rows} />
        ) : (
          <NotRead availability={audit.availability} />
        )}
      </SubSection>
    </>
  );
}

const UNKNOWN_PROVENANCE: ProvenanceView = { origin: "UNKNOWN", basis: "UNKNOWN" };

function ownProvenance(origin: string | null | undefined): ProvenanceView {
  if (origin === "SIMULATED" || origin === "EXTERNAL_HISTORICAL" || origin === "XM_DEMO")
    return { origin, basis: "OWN" };
  return UNKNOWN_PROVENANCE;
}

function KillSwitchBody({ data }: { data: RiskResponse }) {
  const { m } = useI18n();
  const t = m.mvp.incidents;
  const ks = data.kill_switch;
  const unread = stopNotRead(data.meta, ks);
  const level = shownLevel(ks);
  return (
    <>
      <KeyValues
        items={[
          {
            label: t.level,
            value: unread ? (
              <strong>{m.health.simulationStop.value}</strong>
            ) : level !== null ? (
              <StopLevel stop={ks} level={level} />
            ) : (
              <span className="faint">{m.health.availability[ks.availability]}</span>
            ),
          },
          {
            label: t.since,
            value: !unread && ks.since ? <Time at={ks.since} /> : <span className="faint">—</span>,
          },
          ...stopBeatItems(ks, m, unread),
          { label: m.mvp.provenance, value: <Provenance value={ownProvenance(ks.source.data_origin)} /> },
        ]}
      />
      <SimulationStopNote meta={data.meta} />
      <StopDoubtNote meta={data.meta} stop={ks} />
      <p className={s.note}>{t.killSwitchNote}</p>
    </>
  );
}

function LoopBody({ data }: { data: ObservationResponse }) {
  const { m } = useI18n();
  const t = m.mvp.incidents;
  const interrupted = data.series ? data.series.interrupted : null;
  return (
    <KeyValues
      items={[
        {
          label: t.loopOutcome,
          value: data.issue ? <span>{data.issue.outcome}</span> : <span className="faint">{t.noIssue}</span>,
        },
        {
          label: t.loopInterrupted,
          value:
            interrupted === null ? (
              <span className="faint">{m.mvp.unknownFem}</span>
            ) : interrupted ? (
              t.yes
            ) : (
              t.no
            ),
        },
        { label: m.mvp.provenance, value: <Provenance value={ownProvenance(data.source.data_origin)} /> },
      ]}
    />
  );
}

export function IncidentsScreen() {
  const { m } = useI18n();
  const { info } = useDataSource();
  const t = m.mvp.incidents;
  return (
    <>
      <PageHeader title={t.title} />
      <p className={s.note}>{t.intro}</p>
      {info.mock ? <MockIncidents /> : <OperationalIncidents />}
    </>
  );
}

function MockIncidents() {
  const { m } = useI18n();
  return (
    <>
      <MockNote />
      <Panel title={m.mvp.incidents.read} id="incidents">
        <IncidentSections
          blocks={{ availability: "AVAILABLE", rows: MOCK_BLOCKS }}
          refusals={{ availability: "AVAILABLE", rows: MOCK_REFUSALS }}
          audit={{ availability: "AVAILABLE", rows: MOCK_AUDIT }}
        />
      </Panel>
    </>
  );
}

function OperationalIncidents() {
  const { m } = useI18n();
  const t = m.mvp.incidents;
  const risk: UseQueryResult<RiskResponse> = useApiRisk();
  const observation: UseQueryResult<ObservationResponse> = useApiObservation();
  const incidents = useApiIncidents();
  return (
    <>
      <ApiPanel title={t.killSwitch} query={risk} id="incidents-kill-switch">
        {(data) => <KillSwitchBody data={data} />}
      </ApiPanel>
      <ApiPanel title={t.loop} query={observation} id="incidents-loop">
        {(data) => <LoopBody data={data} />}
      </ApiPanel>
      <ApiPanel title={t.read} query={incidents} id="incidents">
        {(data) => (
          <IncidentSections
            blocks={{
              availability: data.blocks_availability,
              rows: data.blocks,
              // The simulation is read (its refusals are) but the service publishes no durable block.
              missing:
                data.blocks_availability === "NOT_DEPLOYED" && data.refusals_availability === "AVAILABLE"
                  ? t.blocksNotPublished
                  : undefined,
            }}
            refusals={{
              availability: data.refusals_availability,
              rows: data.refusals,
              unrecorded: data.unrecorded_refusals,
              lost: data.lost_intents,
            }}
            audit={{ availability: data.audit_availability, rows: data.audit }}
          />
        )}
      </ApiPanel>
    </>
  );
}
