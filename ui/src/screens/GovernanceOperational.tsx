/**
 * Mandats et risques en mode opérationnel (arbitrage de la coordination du 2026-12-18) : consultation seule des routes
 * /api/v1/mandates et /api/v1/risk. Même règles que la vue d'ensemble : une lecture manquée reste indisponible, jamais
 * zéro ni maquette ; l'arrêt d'urgence est un état, sans commande ; aucune action financière.
 *
 * - Un mandat réel n'est jamais « en vigueur » (l'API le dit « réel verrouillé ») ; un mandat expiré est « expiré ».
 * - Un registre non démontré n'a aucun mandat en vigueur ; ses enregistrements retenus ou illisibles sont comptés.
 * - Une utilisation que l'interface ne lit pas est « non lue », jamais zéro.
 * - Brouillons et incidents : aucune source opérationnelle, dit explicitement.
 */
import { Lock, ShieldCheck } from "lucide-react";
import type { DocumentStatus, LimitUsageView, MandateView, RiskResponse } from "@/api/generated";
import { useApiMandates, useApiRisk } from "@/api/hooks";
import { AvailabilityTag, Tag } from "@/components/Badges";
import { Amount, Exact, Percent, Time } from "@/components/Figures";
import { EmptyState, KeyValues, PageHeader, Panel } from "@/components/Panel";
import { useI18n } from "@/i18n";
import { useClockQualified } from "@/lib/clock";
import g from "./governance.module.css";
import { ApiPanel, SourceLine } from "./HealthOverview";
import { MandateAccounts, noAccountToSay } from "./MandateAccounts";
import s from "./screens.module.css";
import { SimulationStopNote, stopNotRead } from "./simulationStop";
import { StopDoubtNote, StopLevel, shownLevel, stopBeatItems } from "./stopReading";

type TagTone = "neutral" | "accent" | "good" | "warning" | "critical" | "muted";

/** « En vigueur » n'est vert que sur une horloge qualifiée : sans D3, la date du jour n'est pas démontrée. */
function statusTone(status: DocumentStatus, qualified: boolean): TagTone {
  switch (status) {
    case "IN_FORCE":
      return qualified ? "good" : "accent";
    case "PENDING":
    case "NOT_STARTED":
      return "neutral";
    case "EXPIRED":
      return "muted";
    case "UNPROVEN":
      return "warning";
    case "REAL_LOCKED":
      return "critical";
  }
}

function StatusTag({ status }: { status: DocumentStatus }) {
  const { m } = useI18n();
  const qualified = useClockQualified();
  return <Tag tone={statusTone(status, qualified)}>{m.governance.status[status]}</Tag>;
}

function MandateCard({ mandate }: { mandate: MandateView }) {
  const { m } = useI18n();
  const l = mandate.limits;
  return (
    <article className={g.mandate} aria-label={`${mandate.mandate_id} v${mandate.version}`}>
      <header className={g.mandateHead}>
        <span className="mono">
          {mandate.mandate_id} · v{mandate.version}
        </span>
        <StatusTag status={mandate.status} />
      </header>
      <KeyValues
        items={[
          {
            label: m.governance.mode,
            value: mandate.mode === "REAL" ? m.governance.modeReal : m.governance.modeDemo,
          },
          {
            label: m.governance.accounts,
            value: <MandateAccounts mandate={mandate} empty="—" />,
          },
          {
            label: m.mandates.validity,
            value: (
              <span>
                <Time at={mandate.valid_from} /> → <Time at={mandate.valid_until} />
              </span>
            ),
          },
          { label: m.governance.effectiveAt, value: <Time at={mandate.effective_at} /> },
          { label: m.mandates.riskPerTrade, value: <Percent value={l.risk_per_trade} digits={2} /> },
          { label: m.mandates.maxPositions, value: <span className="num">{l.max_positions}</span> },
          { label: m.mandates.tradesPerDay, value: <span className="num">{l.max_trades_per_day}</span> },
          { label: m.mandates.capitalFloor, value: <Amount value={l.capital_floor} unit="USD" /> },
          {
            label: m.governance.lossBudget,
            value: <Amount value={mandate.loss_budget_total_usd} unit="USD" />,
          },
          { label: m.governance.approaches, value: mandate.allowed_approaches.join(", ") },
          {
            label: m.governance.strategies,
            value: mandate.allowed_strategies.length > 0 ? mandate.allowed_strategies.join(", ") : "—",
          },
          {
            label: m.governance.envelope,
            value: <span className="mono">{mandate.envelope_sha256.slice(0, 12)}…</span>,
          },
        ]}
      />
      <footer className={g.signature}>
        <ShieldCheck size={14} aria-hidden="true" />
        {m.governance.keyId} <span className="mono">{mandate.key_id}</span>, {m.governance.signedAt}{" "}
        <Time at={mandate.signed_at} />
      </footer>
    </article>
  );
}

export function MandatesHealth() {
  const { m } = useI18n();
  const query = useApiMandates();
  return (
    <>
      <PageHeader title={m.mandates.title} />
      <p className={g.locked} role="note">
        <Lock size={15} aria-hidden="true" />
        {m.mandates.realLocked}
      </p>
      <p className={s.note}>{m.governance.mandatesNote}</p>
      <div className={s.grid}>
        <div className={s.span12}>
          <ApiPanel title={m.mandates.active} query={query} id="gov-mandates">
            {(data) => (
              <>
                {data.availability !== "AVAILABLE" && data.availability !== "NOT_DEPLOYED" ? (
                  <div className={s.stack}>
                    <p className={s.listText}>
                      <AvailabilityTag availability={data.availability} />
                    </p>
                    {data.chain_state ? (
                      <p className={s.note}>
                        {m.governance.chainState(data.chain_state)} ·{" "}
                        {m.governance.notDemonstrated(data.withheld_records, data.unreadable_records)}
                      </p>
                    ) : null}
                  </div>
                ) : null}
                {data.mandates.length === 0 ? (
                  data.availability === "NOT_DEPLOYED" ? (
                    <EmptyState title={m.governance.noMandate} />
                  ) : null
                ) : (
                  <div className={g.mandates}>
                    {data.mandates.map((mandate) => (
                      <MandateCard key={`${mandate.mandate_id}/${mandate.version}`} mandate={mandate} />
                    ))}
                  </div>
                )}
                <p className={s.note}>{m.governance.statusClock}</p>
                <SourceLine source={data.source} readAt={data.meta.generated_at} />
              </>
            )}
          </ApiPanel>
        </div>
        <div className={s.span12}>
          <Panel title={m.mandates.drafts} id="gov-drafts">
            <p className={s.note}>{m.governance.draftsNoSource}</p>
          </Panel>
        </div>
      </div>
    </>
  );
}

/* ---------------------------------------------------------------- Risques */

function LimitValue({ usage }: { usage: LimitUsageView }) {
  if (usage.unit === "FRACTION") return <Percent value={usage.max} digits={2} />;
  if (usage.unit === "USD") return <Amount value={usage.max} unit="USD" />;
  return <Exact value={usage.max} />;
}

function LimitsTable({ data }: { data: RiskResponse }) {
  const { m } = useI18n();
  return (
    <div className={s.stack}>
      {data.mandates.map((mandate) => (
        <table key={mandate.mandate_id} className={s.metricTable}>
          <caption>
            <span className="mono">
              {mandate.mandate_id} · v{mandate.version}
            </span>
            {noAccountToSay(mandate) ? null : (
              <>
                <span className="mono"> · </span>
                <MandateAccounts mandate={mandate} empty={null} />
              </>
            )}
          </caption>
          <thead>
            <tr>
              <th scope="col">{m.risk.limit}</th>
              <th scope="col">{m.governance.max}</th>
              <th scope="col">{m.risk.used}</th>
            </tr>
          </thead>
          <tbody>
            {mandate.limits.map((usage) => (
              <tr key={usage.limit}>
                <th scope="row">{m.governance.limitNames[usage.limit] ?? usage.limit}</th>
                <td>
                  <LimitValue usage={usage} />
                </td>
                <td>
                  {usage.used === null ? (
                    <span className="faint">{m.governance.notRead}</span>
                  ) : (
                    <Exact value={usage.used} />
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ))}
    </div>
  );
}

/**
 * « Positions et trades ne sont pas lus » is only true when no source gives them: a value that is read, or a source
 * that failed to answer, already shows in its own cell.
 */
function positionsAndTradesUnsourced(data: RiskResponse): boolean {
  const counted = data.mandates
    .flatMap((mandate) => mandate.limits)
    .filter((usage) => usage.limit === "max_positions" || usage.limit === "max_trades_per_day");
  return counted.length > 0 && counted.every((usage) => usage.used_availability === "NOT_DEPLOYED");
}

export function RiskHealth() {
  const { m } = useI18n();
  const query = useApiRisk();
  return (
    <>
      <PageHeader title={m.risk.title} />
      <p className={s.note}>{m.governance.riskNote}</p>
      <div className={s.grid}>
        <div className={`${s.span4} ${s.stack}`}>
          <ApiPanel title={m.health.protections} query={query} id="gov-protections">
            {(data) => {
              const ks = data.kill_switch;
              const shown = shownLevel(ks);
              const unread = stopNotRead(data.meta, ks);
              return (
                <>
                  <KeyValues
                    items={[
                      {
                        label: m.health.killSwitch,
                        value: unread ? (
                          <strong>{m.health.simulationStop.value}</strong>
                        ) : shown !== null ? (
                          <StopLevel stop={ks} level={shown} />
                        ) : (
                          <AvailabilityTag availability={ks.availability} />
                        ),
                      },
                      {
                        label: m.health.since,
                        value: !unread && ks.since ? <Time at={ks.since} seconds /> : "—",
                      },
                      ...stopBeatItems(ks, m, unread),
                    ]}
                  />
                  <SimulationStopNote meta={data.meta} />
                  <StopDoubtNote meta={data.meta} stop={ks} />
                  <p className={s.note}>{m.health.noCommand}</p>
                  <SourceLine source={ks.source} readAt={data.meta.generated_at} />
                </>
              );
            }}
          </ApiPanel>
          <ApiPanel title={m.governance.globalBudget} query={query} id="gov-budget">
            {(data) => {
              const b = data.global_budget;
              if (b.budget_id === null)
                return (
                  <>
                    {b.availability === "NOT_DEPLOYED" ? (
                      <EmptyState title={m.governance.globalNone} />
                    ) : (
                      <p className={s.listText}>
                        <AvailabilityTag availability={b.availability} />
                      </p>
                    )}
                    <SourceLine source={b.source} readAt={data.meta.generated_at} />
                  </>
                );
              return (
                <>
                  <KeyValues
                    items={[
                      {
                        label: m.governance.budgetId,
                        value: <span className="mono">{b.budget_id}</span>,
                      },
                      { label: "Version", value: <span className="num">{b.version}</span> },
                      { label: "État", value: b.status ? <StatusTag status={b.status} /> : "—" },
                      { label: m.governance.total, value: <Amount value={b.total_usd} unit="USD" /> },
                      {
                        label: m.governance.consumed,
                        value:
                          b.consumed_usd === null ? (
                            <span className="faint">{m.governance.notRead}</span>
                          ) : (
                            <Amount value={b.consumed_usd} unit="USD" />
                          ),
                      },
                      {
                        label: m.governance.openRisk,
                        value:
                          b.open_risk_usd === null ? (
                            <span className="faint">{m.governance.notRead}</span>
                          ) : (
                            <Amount value={b.open_risk_usd} unit="USD" />
                          ),
                      },
                      {
                        label: m.governance.exhaustedAt,
                        value: b.exhausted_at ? <Time at={b.exhausted_at} /> : "—",
                      },
                    ]}
                  />
                  <SourceLine source={b.source} readAt={data.meta.generated_at} />
                  <SourceLine source={b.consumption_source} readAt={data.meta.generated_at} />
                </>
              );
            }}
          </ApiPanel>
        </div>
        <div className={`${s.span8} ${s.stack}`}>
          <ApiPanel title={m.risk.limits} query={query} id="gov-limits">
            {(data) => (
              <>
                {data.mandates.length > 0 ? (
                  <LimitsTable data={data} />
                ) : data.mandates_availability === "AVAILABLE" ||
                  data.mandates_availability === "NOT_DEPLOYED" ? (
                  <EmptyState title={m.governance.limitsNone} />
                ) : (
                  <div className={s.stack}>
                    <p className={s.listText}>
                      <AvailabilityTag availability={data.mandates_availability} />
                    </p>
                    <p className={s.note}>{m.governance.limitsNotDemonstrated}</p>
                  </div>
                )}
                {positionsAndTradesUnsourced(data) ? <p className={s.note}>{m.governance.usedNote}</p> : null}
              </>
            )}
          </ApiPanel>
          <Panel title={m.risk.incidents} id="gov-incidents">
            <p className={s.note}>{m.governance.incidentsNoSource}</p>
          </Panel>
        </div>
      </div>
    </>
  );
}
