import { getRouteApi } from "@tanstack/react-router";
import { BadgeCheck, CircleDashed, Info, Lock } from "lucide-react";
import { useMemo } from "react";
import { Tab, TabList, TabPanel, Tabs } from "react-aria-components";
import { OriginBadge, Tag } from "@/components/Badges";
import { BarChart } from "@/components/charts/SvgCharts";
import { type Column, DataTable } from "@/components/DataTable";
import { Amount, Percent, Time } from "@/components/Figures";
import { EmptyState, KeyValues, Loaded, PageHeader, Panel } from "@/components/Panel";
import { useDataSource, useExperiments, useExposures, useKnowledge, useStrategies } from "@/data/hooks";
import type { ExperimentView, ExposureView, KnowledgeView, StrategyView } from "@/domain/types";
import { useI18n } from "@/i18n";
import { formatAmount, toNumberForGeometry } from "@/lib/decimal";
import { LabOperational } from "./LabOperational";

import l from "./lab.module.css";
import s from "./screens.module.css";

const routeApi = getRouteApi("/lab");
type LabTab = "experiments" | "strategies" | "knowledge" | "exposures";
const TABS: LabTab[] = ["experiments", "strategies", "knowledge", "exposures"];

function useOutcomeLabel() {
  const { m } = useI18n();
  return (e: ExperimentView): { label: string; tone: "good" | "neutral" | "muted" | "accent" } => {
    if (e.state === "RUNNING") return { label: m.lab.running, tone: "accent" };
    if (e.state === "ABANDONED") return { label: m.lab.abandoned, tone: "muted" };
    // A positive conclusion is a research result, not a qualification: never shown in the "good" status tone.
    if (e.outcome === "POSITIVE") return { label: m.lab.positive, tone: "accent" };
    if (e.outcome === "NEGATIVE") return { label: m.lab.negative, tone: "neutral" };
    return { label: m.lab.inconclusive, tone: "muted" };
  };
}

/**
 * Mean R and its 95 % interval against zero. Geometry from numbers, every printed figure from the exact strings.
 */
function IntervalPlot({ experiment }: { experiment: ExperimentView }) {
  const { locale } = useI18n();
  const { mean_r, ci_low, ci_high } = experiment;
  if (mean_r === null || ci_low === null || ci_high === null) return null;
  const lo = toNumberForGeometry(ci_low);
  const hi = toNumberForGeometry(ci_high);
  const mean = toNumberForGeometry(mean_r);
  const extent = Math.max(0.3, Math.abs(lo), Math.abs(hi)) * 1.15;
  const width = 480;
  const x = (v: number) => 16 + ((v + extent) / (2 * extent)) * (width - 32);
  const fmt = (v: string) => formatAmount(v, { digits: 2, signed: true, locale });
  const crossesZero = lo <= 0 && hi >= 0;
  return (
    <figure className={l.interval}>
      <svg
        viewBox={`0 0 ${width} 56`}
        width="100%"
        height={56}
        role="img"
        aria-label={`R moyen ${fmt(mean_r)}, intervalle à 95 % de ${fmt(ci_low)} à ${fmt(ci_high)}${crossesZero ? ", l'intervalle contient zéro" : ""}.`}
      >
        <line x1={16} x2={width - 16} y1={28} y2={28} className={l.axis} />
        <line x1={x(0)} x2={x(0)} y1={10} y2={46} className={l.zero} />
        <text x={x(0)} y={8} className={l.tick} textAnchor="middle">
          0
        </text>
        <line x1={x(lo)} x2={x(hi)} y1={28} y2={28} className={l.ci} />
        <line x1={x(lo)} x2={x(lo)} y1={21} y2={35} className={l.ci} />
        <line x1={x(hi)} x2={x(hi)} y1={21} y2={35} className={l.ci} />
        <circle cx={x(mean)} cy={28} r={5} className={l.mean} />
        <text x={x(lo)} y={52} className={l.tick} textAnchor="middle">
          {fmt(ci_low)}
        </text>
        <text x={x(hi)} y={52} className={l.tick} textAnchor="middle">
          {fmt(ci_high)}
        </text>
      </svg>
      <figcaption className={s.note}>
        {crossesZero ? "L'intervalle contient zéro : l'effet n'est pas établi." : "L'intervalle exclut zéro."}
      </figcaption>
    </figure>
  );
}

function ExperimentDetail({ experiment }: { experiment: ExperimentView }) {
  const { m } = useI18n();
  const outcome = useOutcomeLabel()(experiment);
  const bars = useMemo(
    () =>
      experiment.r_histogram.map((b) => ({
        key: b.bucket,
        label: b.bucket,
        value: String(b.count),
        display: `${b.count} observations`,
      })),
    [experiment],
  );
  return (
    <Panel
      title={
        <span className={l.detailTitle}>
          <span className="mono">{experiment.experiment_id}</span>
          {experiment.title}
        </span>
      }
      origin={experiment.data_origin}
      actions={<Tag tone={outcome.tone}>{outcome.label}</Tag>}
      flush
    >
      {experiment.outcome === "POSITIVE" ? (
        <div className={s.section}>
          <div className={s.callout} data-tone="warning">
            <Info size={15} aria-hidden="true" />
            <span>{m.lab.positiveIsNotQualification}</span>
          </div>
        </div>
      ) : null}
      <div className={s.section}>
        <h3 className={s.sectionTitle}>{m.lab.hypothesis}</h3>
        <p className={s.prose}>{experiment.hypothesis}</p>
        <KeyValues
          items={[
            { label: m.lab.strategy, value: <span className="mono">{experiment.strategy_id}</span> },
            { label: m.lab.dataset, value: <span className="mono">{experiment.dataset}</span> },
            {
              label: m.lab.sealed,
              value: experiment.sealed_holdout ? (
                <span className={l.inline}>
                  <Lock size={13} aria-hidden="true" /> {m.common.yes}
                </span>
              ) : (
                m.common.no
              ),
            },
            {
              label: m.lab.observations,
              value: <span className="num">{experiment.observations.toLocaleString("fr-FR")}</span>,
            },
            { label: "Ouverte le", value: <Time at={experiment.started_at} /> },
          ]}
        />
      </div>
      <div className={s.section}>
        <h3 className={s.sectionTitle}>
          {m.lab.meanR} et {m.lab.interval.toLowerCase()}
        </h3>
        {experiment.mean_r === null ? (
          <p className={s.note}>{m.lab.pendingStats}</p>
        ) : (
          <>
            <div className={s.figureGrid}>
              <span className={s.figure}>
                <span className={s.cellLabel}>{m.lab.meanR}</span>
                <Amount value={experiment.mean_r} signed unit="R" />
              </span>
              <span className={s.figure}>
                <span className={s.cellLabel}>{m.lab.interval}</span>
                <span>
                  [<Amount value={experiment.ci_low} signed /> ; <Amount value={experiment.ci_high} signed />]
                </span>
              </span>
              <span className={s.figure}>
                <span className={s.cellLabel}>{m.lab.pValue}</span>
                <Amount value={experiment.adjusted_p} digits={3} />
              </span>
            </div>
            <IntervalPlot experiment={experiment} />
          </>
        )}
      </div>
      <div className={s.section}>
        <h3 className={s.sectionTitle}>{m.lab.distribution}</h3>
        <BarChart
          data={bars}
          height={150}
          title={`${m.lab.distribution}, ${experiment.experiment_id}`}
          colorNeutral="var(--series-neutral)"
        />
        {experiment.state === "RUNNING" ? (
          <p className={s.note}>Distribution partielle : l'expérience est en cours.</p>
        ) : null}
      </div>
    </Panel>
  );
}

function Experiments() {
  const { m } = useI18n();
  const search = routeApi.useSearch();
  const navigate = routeApi.useNavigate();
  const query = useExperiments();
  const outcomeOf = useOutcomeLabel();
  const columns = useMemo<Column<ExperimentView>[]>(
    () => [
      {
        id: "title",
        header: "Expérience",
        cell: (e) => (
          <span className={l.titleCell}>
            <span>{e.title}</span>
            <span className="mono faint">{e.experiment_id}</span>
          </span>
        ),
        sortValue: (e) => e.experiment_id,
      },
      {
        id: "result",
        header: m.lab.result,
        cell: (e) => {
          const o = outcomeOf(e);
          return <Tag tone={o.tone}>{o.label}</Tag>;
        },
        sortValue: (e) => e.outcome ?? e.state,
      },
      {
        id: "n",
        header: m.lab.observations,
        cell: (e) => <span className="num">{e.observations}</span>,
        sortValue: (e) => e.observations,
        align: "end",
      },
      {
        id: "r",
        header: m.lab.meanR,
        cell: (e) => <Amount value={e.mean_r} signed />,
        sortValue: (e) => e.mean_r,
        align: "end",
      },
      {
        id: "p",
        header: m.lab.pValue,
        cell: (e) => <Amount value={e.adjusted_p} digits={3} />,
        sortValue: (e) => e.adjusted_p,
        align: "end",
        priority: "low",
      },
      {
        id: "origin",
        header: m.common.source,
        cell: (e) => <OriginBadge origin={e.data_origin} />,
        priority: "low",
      },
    ],
    [m, outcomeOf],
  );
  return (
    <Loaded query={query} rows={8}>
      {(items, meta) => {
        const selected = items.find((e) => e.experiment_id === search.exp) ?? items[0];
        return (
          <div className={s.splitEven}>
            <Panel title={m.lab.experiments} origin={meta.data_origin} asOf={meta.as_of} flush>
              <DataTable
                rows={items}
                columns={columns}
                rowKey={(e) => e.experiment_id}
                caption={m.lab.experiments}
                selectedKey={selected?.experiment_id ?? null}
                onRowAction={(e) => void navigate({ search: (p) => ({ ...p, exp: e.experiment_id }) })}
                empty={<EmptyState title={m.lab.noExperiment} />}
              />
              <p className={`${s.note} ${l.footNote}`}>{m.lab.negativeKept}</p>
            </Panel>
            <div className={s.sticky}>{selected ? <ExperimentDetail experiment={selected} /> : null}</div>
          </div>
        );
      }}
    </Loaded>
  );
}

function Strategies() {
  const { m } = useI18n();
  const query = useStrategies();
  const columns = useMemo<Column<StrategyView>[]>(
    () => [
      {
        id: "title",
        header: m.lab.strategy,
        cell: (st) => (
          <span className={l.titleCell}>
            <span>{st.title}</span>
            <span className="mono faint">{st.strategy_id}</span>
          </span>
        ),
        sortValue: (st) => st.strategy_id,
      },
      {
        id: "version",
        header: m.lab.version,
        cell: (st) => <span className="mono">{st.version}</span>,
        priority: "low",
      },
      {
        id: "horizon",
        header: m.lab.horizon,
        cell: (st) => m.lab.horizons[st.horizon],
        sortValue: (st) => st.horizon,
      },
      {
        id: "status",
        header: m.lab.status,
        cell: (st) => (
          <Tag
            tone={
              st.status === "DEMO_ADMITTED" || st.status === "OFFENSIVE_QUALIFIED"
                ? "good"
                : st.status === "RETIRED" || st.status === "SUSPENDED"
                  ? "muted"
                  : "neutral"
            }
          >
            {m.lab.statuses[st.status]}
          </Tag>
        ),
        sortValue: (st) => st.status,
      },
      {
        id: "signed",
        header: m.lab.statusDecision,
        cell: (st) =>
          st.status_signed ? (
            <span className={l.inline}>
              <BadgeCheck size={14} className={s.ok} aria-hidden="true" /> Signée
            </span>
          ) : (
            <span className={`${l.inline} faint`}>
              <CircleDashed size={14} aria-hidden="true" /> {m.lab.unsigned}
            </span>
          ),
        sortValue: (st) => (st.status_signed ? 1 : 0),
      },
      {
        id: "exps",
        header: m.lab.experiments,
        cell: (st) => <span className="num">{st.experiments}</span>,
        sortValue: (st) => st.experiments,
        align: "end",
        priority: "low",
      },
      {
        id: "changed",
        header: m.lab.lastChange,
        cell: (st) => <Time at={st.last_change_at} />,
        sortValue: (st) => st.last_change_at,
        priority: "low",
      },
    ],
    [m],
  );
  return (
    <Loaded query={query} rows={6}>
      {(items, meta) => (
        <Panel title={m.lab.strategies} origin={meta.data_origin} asOf={meta.as_of} flush>
          <DataTable
            rows={items}
            columns={columns}
            rowKey={(st) => st.strategy_id}
            caption={m.lab.strategies}
          />
          <p className={`${s.note} ${l.footNote}`}>
            Un statut ne change que par une décision signée du propriétaire ; une stratégie non signée ne
            trade pas en démo.
          </p>
        </Panel>
      )}
    </Loaded>
  );
}

function Knowledge() {
  const { m } = useI18n();
  const query = useKnowledge();
  return (
    <Loaded query={query} rows={6}>
      {(items: KnowledgeView[], meta) => (
        <Panel title={m.lab.knowledge} origin={meta.data_origin} asOf={meta.as_of} flush>
          {items.length === 0 ? (
            <EmptyState title="Aucune connaissance consignée." />
          ) : (
            <ul className={s.list}>
              {items.map((k) => (
                <li key={k.knowledge_id} className={s.listItem}>
                  <div className={s.listMain}>
                    <span className={s.listTitle}>{k.statement}</span>
                    <span className={s.listText}>
                      <span className="mono">{k.knowledge_id}</span> · {m.lab.scope} : {k.scope} ·{" "}
                      <Time at={k.updated_at} />
                    </span>
                  </div>
                  <span className={l.knowledgeMeta}>
                    <Tag
                      tone={k.status === "SUPPORTED" ? "good" : k.status === "REFUTED" ? "neutral" : "muted"}
                    >
                      {m.lab.knowledgeStatus[k.status]}
                    </Tag>
                    <span className={s.sub}>
                      {m.lab.confidence} <Percent value={k.confidence} digits={0} />
                    </span>
                    {k.data_origins.map((o) => (
                      <OriginBadge key={o} origin={o} />
                    ))}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </Panel>
      )}
    </Loaded>
  );
}

function Exposures() {
  const { m } = useI18n();
  const query = useExposures();
  const columns = useMemo<Column<ExposureView>[]>(
    () => [
      {
        id: "id",
        header: "N°",
        cell: (e) => <span className="mono">{e.exposure_id}</span>,
        sortValue: (e) => e.exposure_id,
      },
      {
        id: "dataset",
        header: m.lab.dataset,
        cell: (e) => <span className="mono">{e.dataset}</span>,
        sortValue: (e) => e.dataset,
      },
      { id: "source", header: m.common.source, cell: (e) => e.price_source, priority: "low" },
      { id: "period", header: m.lab.period, cell: (e) => <span className="num">{e.period}</span> },
      {
        id: "kind",
        header: m.lab.kind,
        cell: (e) => (
          <Tag tone={e.kind === "CONFIRMATORY" ? "warning" : "neutral"}>{m.lab.exposureKind[e.kind]}</Tag>
        ),
        sortValue: (e) => e.kind,
      },
      {
        id: "exps",
        header: m.lab.experiments,
        cell: (e) => <span className="num">{e.experiments}</span>,
        sortValue: (e) => e.experiments,
        align: "end",
      },
    ],
    [m],
  );
  return (
    <Loaded query={query} rows={6}>
      {(items, meta) => (
        <Panel title={m.lab.exposures} origin={meta.data_origin} asOf={meta.as_of} flush>
          <DataTable rows={items} columns={columns} rowKey={(e) => e.exposure_id} caption={m.lab.exposures} />
          <p className={`${s.note} ${l.footNote}`}>{m.lab.exposureHint}</p>
        </Panel>
      )}
    </Loaded>
  );
}

/** Mode opérationnel : les séances simulées lues par /simulations ; le reste du laboratoire reste sans source. */
export function LabScreen() {
  const { info } = useDataSource();
  return info.mock ? <MockLabScreen /> : <LabOperational />;
}

function MockLabScreen() {
  const { m } = useI18n();
  const search = routeApi.useSearch();
  const navigate = routeApi.useNavigate();
  const tab: LabTab = TABS.includes(search.tab as LabTab) ? (search.tab as LabTab) : "experiments";
  return (
    <>
      <PageHeader title={m.lab.title} />
      <Tabs
        className={s.tabs}
        selectedKey={tab}
        onSelectionChange={(key) =>
          void navigate({ search: { tab: key === "experiments" ? undefined : String(key) } })
        }
      >
        <TabList className={s.tabList} aria-label={m.lab.title}>
          {TABS.map((t) => (
            <Tab key={t} id={t} className={s.tab}>
              {m.lab[t]}
            </Tab>
          ))}
        </TabList>
        <TabPanel id="experiments">
          <Experiments />
        </TabPanel>
        <TabPanel id="strategies">
          <Strategies />
        </TabPanel>
        <TabPanel id="knowledge">
          <Knowledge />
        </TabPanel>
        <TabPanel id="exposures">
          <Exposures />
        </TabPanel>
      </Tabs>
    </>
  );
}
