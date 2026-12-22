import { Link } from "@tanstack/react-router";
import { OctagonX, ShieldCheck } from "lucide-react";
import { OriginBadge, ServiceTag, SeverityTag, TraderTag } from "@/components/Badges";
import { ControlChain } from "@/components/ControlChain";
import { Sparkline } from "@/components/charts/SvgCharts";
import { Amount, Percent, Time } from "@/components/Figures";
import { EmptyState, Loaded, Meter, PageHeader, Panel, PendingAction } from "@/components/Panel";
import { useDataSource, useOverview } from "@/data/hooks";
import type { DataOrigin, Overview, TraderSummary } from "@/domain/types";
import { useI18n } from "@/i18n";
import { formatAmount, toNumberForGeometry } from "@/lib/decimal";
import { formatElapsed } from "@/lib/time";
import { HealthOverview } from "./HealthOverview";
import { killSwitchText } from "./killSwitchText";
import s from "./screens.module.css";

const SERIES_VAR = {
  "trader-a": "var(--series-a)",
  "trader-b": "var(--series-b)",
  "trader-c": "var(--series-c)",
} as const;

function TraderStrip({ traders }: { traders: TraderSummary[] }) {
  const { m, locale } = useI18n();
  return (
    <div className={s.traderRows}>
      <div className={`${s.traderRow} ${s.headRow}`} aria-hidden="true">
        <span>{m.common.trader}</span>
        <span>{m.overview.equity}</span>
        <span>{m.overview.result}</span>
        <span>{m.overview.drawdown}</span>
        <span>{m.overview.lossBudget}</span>
        <span>{m.overview.openPositions}</span>
      </div>
      {traders.map((t) => {
        const consumed =
          toNumberForGeometry(t.loss_budget_consumed) / toNumberForGeometry(t.loss_budget_total);
        return (
          <Link key={t.id} to="/traders" className={s.traderRow}>
            <span className={s.traderIdent}>
              <TraderTag trader={t.id} />
              <span className={s.sub}>
                {m.approach[t.approach]} · <span className="mono">{t.account_ref}</span>
                {t.state === "PAUSED" ? " · en pause" : ""}
              </span>
            </span>
            <span className={s.equityCell}>
              <span>
                <span className={s.inlineLabel}>{m.overview.equity}</span>
                <Amount value={t.equity} className={s.big} />
                <span className="unit"> USD</span>
              </span>
              <Sparkline
                points={t.equity_series.slice(-42).map((p) => p.v)}
                color={SERIES_VAR[t.id]}
                width={88}
                label={`Équité de ${t.label} sur 7 jours, de ${formatAmount(t.equity_series.at(-42)?.v ?? t.equity, { locale })} à ${formatAmount(t.equity, { locale })} USD`}
              />
            </span>
            <span>
              <span className={s.inlineLabel}>{m.overview.result}</span>
              <Amount value={t.trading_result} signed unit="USD" />
              <span className={s.sub}>
                {" "}
                <Percent value={t.result_fraction} signed digits={2} />
              </span>
            </span>
            <span>
              <span className={s.inlineLabel}>{m.overview.drawdown}</span>
              <Percent value={t.max_drawdown_fraction} digits={1} />
            </span>
            <span className={s.budgetCell}>
              <Meter
                label={<span className={s.inlineLabel}>{m.overview.lossBudget}</span>}
                fraction={consumed}
                valueText={
                  <>
                    <Amount value={t.loss_budget_consumed} /> / <Amount value={t.loss_budget_total} /> USD
                  </>
                }
              />
            </span>
            <span className="num">
              <span className={s.inlineLabel}>{m.overview.openPositions}</span>
              {t.open_positions}
            </span>
          </Link>
        );
      })}
    </div>
  );
}

const SEVERITY_RANK = { CRITICAL: 0, WARNING: 1, INFO: 2 } as const;

/**
 * Phone only: what needs attention first — open incidents by severity, the protections (emergency stop and
 * integrity) and the freshness and provenance of the figures. The same panels sit in the side column on wider
 * screens, where this strip is not rendered.
 */
function PriorityStrip({ o, meta }: { o: Overview; meta: { data_origin: DataOrigin; as_of: string } }) {
  const { m } = useI18n();
  const urgent = [...o.alerts]
    .filter((a) => a.severity !== "INFO")
    .sort((a, b) => SEVERITY_RANK[a.severity] - SEVERITY_RANK[b.severity]);
  return (
    <section className={`${s.span12} ${s.priorityStrip}`} aria-label={m.overview.priorities}>
      <div className={s.priorityBlock}>
        <h2 className={s.sectionTitle}>{m.overview.incidents}</h2>
        {urgent.length === 0 ? (
          <p className={s.listText}>{m.overview.noIncident}</p>
        ) : (
          <ul className={s.list}>
            {urgent.slice(0, 3).map((a) => (
              <li key={a.alert_id} className={s.listItem}>
                <SeverityTag severity={a.severity} />
                <span className={s.listMain}>
                  <span className={s.listTitle}>{a.message}</span>
                </span>
                <span className={s.sub}>
                  <Time at={a.raised_at} date={false} />
                </span>
              </li>
            ))}
          </ul>
        )}
        <Link to="/risk" className={s.linkButton}>
          {m.overview.seeIncidents}
        </Link>
      </div>
      <div className={s.priorityBlock}>
        <h2 className={s.sectionTitle}>{m.overview.protections}</h2>
        <div className={s.killSwitch}>
          <span className={s.listText}>{m.overview.killSwitch}</span>
          <span className={s.killState}>{killSwitchText(o.kill_switch, m)}</span>
        </div>
        <p className={s.note}>{m.overview.killSwitchMobileNote}</p>
        <div className={s.killSwitch}>
          <span className={s.listText}>{m.overview.lastVerify}</span>
          <span>
            <ServiceTag state={o.integrity.verify_ok ? "ok" : "down"} /> · il y a{" "}
            {formatElapsed(o.integrity.last_verify_at, meta.as_of)}
          </span>
        </div>
      </div>
      <div className={s.priorityBlock}>
        <h2 className={s.sectionTitle}>{m.overview.freshness}</h2>
        <div className={s.killSwitch}>
          <OriginBadge origin={meta.data_origin} />
          <span className={s.listText}>
            {m.common.asOf} <Time at={meta.as_of} date={false} /> {m.common.utc}
          </span>
        </div>
      </div>
    </section>
  );
}

function MockOverview() {
  const { m } = useI18n();
  const query = useOverview();

  return (
    <>
      <PageHeader title={m.overview.title} />
      <Loaded query={query} rows={8}>
        {(o, meta) => (
          <div className={s.grid}>
            <PriorityStrip o={o} meta={meta} />
            <div className={`${s.span8} ${s.stack}`}>
              <Panel title={m.overview.traders} origin={meta.data_origin} asOf={meta.as_of} flush>
                <TraderStrip traders={o.traders} />
              </Panel>

              <div className={s.grid}>
                <div className={s.span6}>
                  <Panel
                    title={m.overview.recentDecisions}
                    origin={meta.data_origin}
                    flush
                    actions={
                      <Link to="/decisions" className={s.linkButton}>
                        {m.overview.seeAll}
                      </Link>
                    }
                  >
                    <div>
                      {o.recent_decisions.map((d) => (
                        <Link
                          key={d.decision_id}
                          to="/decisions"
                          search={{ id: d.decision_id }}
                          className={s.decisionRow}
                        >
                          <TraderTag trader={d.trader} withName={false} />
                          <span className={s.listMain}>
                            <span className={`${s.listTitle} ${s.ellipsis}`}>
                              {d.symbol} · {m.decisions.outcomes[d.outcome]}
                            </span>
                            <span className={`${s.listText} ${s.ellipsis}`}>{d.headline}</span>
                          </span>
                          <span style={{ display: "grid", justifyItems: "end", gap: 4 }}>
                            <ControlChain chain={d.chain} compact />
                            <span className={s.sub}>
                              <Time at={d.at} date={false} />
                            </span>
                          </span>
                        </Link>
                      ))}
                    </div>
                  </Panel>
                </div>
                <div className={s.span6}>
                  <Panel title={m.overview.alerts} origin={meta.data_origin} flush>
                    {o.alerts.length === 0 ? (
                      <EmptyState title={m.overview.noAlerts} />
                    ) : (
                      <ul className={s.list}>
                        {o.alerts.map((a) => (
                          <li key={a.alert_id} className={s.listItem}>
                            <SeverityTag severity={a.severity} />
                            <span className={s.listMain}>
                              <span className={s.listTitle}>{a.message}</span>
                              <span className={s.listText}>
                                {a.source} · <span className="mono">{a.code}</span>
                              </span>
                            </span>
                            <span className={s.sub}>
                              <Time at={a.raised_at} date={false} />
                            </span>
                          </li>
                        ))}
                      </ul>
                    )}
                  </Panel>
                </div>
              </div>
            </div>

            <div className={`${s.span4} ${s.stack}`}>
              <div className={s.desktopOnly}>
                <Panel title={m.overview.killSwitch}>
                  <div className={s.killSwitch}>
                    <span className={s.killState}>
                      {o.kill_switch.availability === "AVAILABLE" ? (
                        <ShieldCheck size={18} className={s.ok} aria-hidden="true" />
                      ) : null}
                      {killSwitchText(o.kill_switch, m)}
                    </span>
                    <PendingAction
                      label={m.overview.killSwitchAction}
                      milestone="1.8"
                      icon={<OctagonX size={14} aria-hidden="true" />}
                    />
                  </div>
                </Panel>
              </div>

              <div className={s.desktopOnly}>
                <Panel title={m.overview.integrity} origin={meta.data_origin}>
                  <div className={s.stack} style={{ gap: 10 }}>
                    <div className={s.killSwitch}>
                      <span className={s.listText}>{m.overview.lastVerify}</span>
                      <span>
                        <ServiceTag state={o.integrity.verify_ok ? "ok" : "down"} /> · il y a{" "}
                        {formatElapsed(o.integrity.last_verify_at, meta.as_of)}
                      </span>
                    </div>
                    <div className={s.killSwitch}>
                      <span className={s.listText}>{m.overview.checkpoint}</span>
                      <span>
                        <ServiceTag state={o.integrity.checkpoint_ok ? "ok" : "down"} /> · il y a{" "}
                        {formatElapsed(o.integrity.checkpoint_at, meta.as_of)}
                      </span>
                    </div>
                  </div>
                </Panel>
              </div>

              <Panel title={m.overview.services} origin={meta.data_origin} flush>
                <div>
                  {o.services.map((svc) => (
                    <div key={svc.id} className={s.serviceRow}>
                      <span className={s.listTitle}>{svc.name}</span>
                      <ServiceTag state={svc.state} />
                      <span className={s.listText}>
                        {svc.milestone ? `Jalon ${svc.milestone}` : svc.detail}
                      </span>
                      <span className={s.sub}>{svc.version ?? ""}</span>
                    </div>
                  ))}
                </div>
              </Panel>

              <Panel title={m.overview.costs} origin={meta.data_origin}>
                <Meter
                  label={
                    <>
                      <Amount value={o.costs_month.total} unit="USD" />{" "}
                      {m.overview.budgetOf(`${formatAmount(o.costs_month.budget, { locale: "fr-FR" })} USD`)}
                    </>
                  }
                  fraction={
                    toNumberForGeometry(o.costs_month.total) / toNumberForGeometry(o.costs_month.budget)
                  }
                  valueText={
                    <Percent
                      value={(Number(o.costs_month.total) / Number(o.costs_month.budget)).toFixed(4)}
                      digits={0}
                    />
                  }
                />
                <div className={s.figureGrid} style={{ marginTop: 12 }}>
                  <span className={s.figure}>
                    <span className={s.cellLabel}>Modèles d'IA</span>
                    <Amount value={o.costs_month.ai} />
                  </span>
                  <span className={s.figure}>
                    <span className={s.cellLabel}>Données</span>
                    <Amount value={o.costs_month.data} />
                  </span>
                  <span className={s.figure}>
                    <span className={s.cellLabel}>Infrastructure</span>
                    <Amount value={o.costs_month.infra} />
                  </span>
                </div>
              </Panel>

              <Panel title={m.overview.sessions}>
                <div className={s.sessions}>
                  {o.sessions.map((session) => (
                    <div key={session.name} className={s.session} data-open={session.open || undefined}>
                      <strong>{session.name}</strong>
                      <span className="num">
                        {session.opens_utc}–{session.closes_utc}
                      </span>
                      <span className={s.sessionState}>{session.open ? "Ouverte" : "Fermée"}</span>
                    </div>
                  ))}
                </div>
              </Panel>
            </div>
          </div>
        )}
      </Loaded>
    </>
  );
}

/** Mock mode shows the marked mock-ups; operational mode reads the API only, never both (see `src/data/mode.ts`). */
export function OverviewScreen() {
  const { info } = useDataSource();
  return info.mock ? <MockOverview /> : <HealthOverview />;
}
