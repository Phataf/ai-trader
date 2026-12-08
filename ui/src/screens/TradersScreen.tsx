import { getRouteApi } from "@tanstack/react-router";
import { Info } from "lucide-react";
import { type ReactNode, useCallback, useMemo } from "react";
import { Tag, TraderTag } from "@/components/Badges";
import { type LineSpec, TimeChart } from "@/components/charts/TimeChart";
import { Amount, Percent, Time } from "@/components/Figures";
import { EmptyState, KeyValues, Loaded, PageHeader, Panel, Segmented } from "@/components/Panel";
import { ScrollRegion } from "@/components/ScrollRegion";
import { useCampaign, useTraders } from "@/data/hooks";
import type { DataOrigin, TraderSummary } from "@/domain/types";
import { useI18n } from "@/i18n";
import { formatAmount, subtractDecimal } from "@/lib/decimal";
import s from "./screens.module.css";

const routeApi = getRouteApi("/traders");

const COLOR = { "trader-a": "seriesA", "trader-b": "seriesB", "trader-c": "seriesC" } as const;

function cutoff(period: "7d" | "30d" | "all", asOf: string): string | null {
  if (period === "all") return null;
  const days = period === "7d" ? 7 : 30;
  return new Date(Date.parse(asOf) - days * 86_400_000).toISOString();
}

function MetricsTable({ traders }: { traders: TraderSummary[] }) {
  const { m } = useI18n();
  const rows: { label: string; cell: (t: TraderSummary) => ReactNode }[] = [
    { label: m.traders.tradingResult, cell: (t) => <Amount value={t.trading_result} signed /> },
    {
      label: m.traders.directCosts,
      cell: (t) => <Amount value={t.direct_costs === "0.00" ? "0.00" : `-${t.direct_costs}`} signed />,
    },
    {
      label: m.traders.resultAfterDirect,
      cell: (t) => <Amount value={subtractDecimal(t.trading_result, t.direct_costs)} signed />,
    },
    { label: m.traders.tradesCount, cell: (t) => <span className="num">{t.trades}</span> },
    {
      label: m.traders.winRate,
      cell: (t) => <Percent value={(t.wins / t.trades).toFixed(4)} digits={1} />,
    },
    { label: m.traders.meanR, cell: (t) => <Amount value={t.mean_r} signed unit="R" /> },
    { label: m.traders.maxDrawdown, cell: (t) => <Percent value={t.max_drawdown_fraction} digits={1} /> },
    {
      label: m.traders.lossBudgetUsed,
      cell: (t) => (
        <span className="num">
          <Amount value={t.loss_budget_consumed} /> / <Amount value={t.loss_budget_total} />
        </span>
      ),
    },
  ];
  return (
    <ScrollRegion label={m.traders.metrics}>
      <table className={s.metricTable}>
        <caption className="visually-hidden">{m.traders.metrics}</caption>
        <thead>
          <tr>
            <th scope="col">{m.traders.metric}</th>
            {traders.map((t) => (
              <th key={t.id} scope="col" data-align="end">
                <TraderTag trader={t.id} />
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.label}>
              <th scope="row">{r.label}</th>
              {traders.map((t) => (
                <td key={t.id} data-align="end">
                  {r.cell(t)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </ScrollRegion>
  );
}

function EquityPanel({
  traders,
  origin,
  asOf,
  period,
}: {
  traders: TraderSummary[];
  origin: DataOrigin;
  asOf: string;
  period: "7d" | "30d" | "all";
}) {
  const { m, locale } = useI18n();
  const from = cutoff(period, asOf);
  const lines = useMemo<LineSpec[]>(
    () =>
      traders.map((t) => ({
        id: t.id,
        label: `Trader ${t.letter}`,
        color: COLOR[t.id],
        points: from ? t.equity_series.filter((p) => p.t >= from) : t.equity_series,
      })),
    [traders, from],
  );
  const format = useCallback((v: string) => `${formatAmount(v, { locale })} USD`, [locale]);
  const summary = traders
    .map((t) => `${t.label} : équité ${formatAmount(t.equity, { locale })} USD`)
    .join(" ; ");
  return (
    <Panel title={m.traders.equityCurves} origin={origin} asOf={asOf}>
      <div className={s.legend} style={{ marginBottom: 8 }}>
        {traders.map((t) => (
          <span key={t.id} style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
            <TraderTag trader={t.id} />
            <Amount value={t.equity} unit="USD" />
            <Amount value={t.trading_result} signed />
          </span>
        ))}
      </div>
      <TimeChart
        lines={lines}
        summary={`${m.traders.equityCurves}. ${summary}`}
        format={format}
        height={300}
      />
    </Panel>
  );
}

export function TradersScreen() {
  const { m } = useI18n();
  const search = routeApi.useSearch();
  const navigate = routeApi.useNavigate();
  const mode = search.mode ?? "controlled";
  const period = search.period ?? "30d";
  const traders = useTraders();
  const campaign = useCampaign();

  return (
    <>
      <PageHeader title={m.traders.title}>
        <Segmented
          label="Type d'expérience"
          value={mode}
          onChange={(value) =>
            void navigate({ search: (prev) => ({ ...prev, mode: value === "free" ? "free" : undefined }) })
          }
          options={[
            { id: "controlled", label: m.traders.controlled },
            { id: "free", label: m.traders.free },
          ]}
        />
        <Segmented
          label={m.common.period}
          value={period}
          onChange={(value) => void navigate({ search: (prev) => ({ ...prev, period: value }) })}
          options={[
            { id: "7d", label: "7 j" },
            { id: "30d", label: "30 j" },
            { id: "all", label: m.common.all },
          ]}
        />
      </PageHeader>

      {mode === "free" ? (
        <Panel title={m.traders.free}>
          <EmptyState title={m.traders.noFreeResearch}>{m.traders.freeHint}</EmptyState>
        </Panel>
      ) : (
        <div className={s.grid}>
          <div className={`${s.span8} ${s.stack}`}>
            <Loaded query={traders} rows={10}>
              {(list, meta) => (
                <>
                  <EquityPanel traders={list} origin={meta.data_origin} asOf={meta.as_of} period={period} />
                  <Panel title={m.traders.metrics} origin={meta.data_origin} asOf={meta.as_of} flush>
                    <MetricsTable traders={list} />
                    {(campaign.data?.data.condition_gaps.length ?? 0) > 0 ? (
                      <div className={s.section}>
                        <div className={s.callout} data-tone="warning">
                          <Info size={15} aria-hidden="true" />
                          <span>{m.traders.notComparableNote}</span>
                        </div>
                      </div>
                    ) : null}
                    <div className={s.section}>
                      <div className={s.callout}>
                        <Info size={15} aria-hidden="true" />
                        <span>{m.traders.evidenceNote}</span>
                      </div>
                    </div>
                  </Panel>
                </>
              )}
            </Loaded>
          </div>
          <div className={`${s.span4} ${s.stack}`}>
            <Loaded query={campaign}>
              {(c, meta) => (
                <Panel title={m.traders.campaign} origin={meta.data_origin}>
                  <div className={s.stack} style={{ gap: 12 }}>
                    <div>
                      <strong>{c.title}</strong>
                      <div className={s.sub}>
                        <span className="mono">{c.campaign_id}</span> · version {c.version} · depuis le{" "}
                        <Time at={c.starts_at} date />
                      </div>
                    </div>
                    <div className={s.toolbar}>
                      {c.condition_gaps.length === 0 ? (
                        <Tag tone="accent">{m.traders.controlled}</Tag>
                      ) : (
                        <Tag tone="warning">{m.traders.notComparable}</Tag>
                      )}
                      <Tag tone="muted">modèle de coûts {c.cost_model_version}</Tag>
                    </div>
                    <p className={s.note}>
                      {c.condition_gaps.length === 0 ? m.traders.controlledHint : m.traders.notComparableHint}
                    </p>
                    {c.condition_gaps.length > 0 ? (
                      <div>
                        <h3 className={s.sectionTitle}>{m.traders.conditionGaps}</h3>
                        <ul className={s.gapList}>
                          {c.condition_gaps.map((g) => (
                            <li key={g.label}>
                              <strong>{g.label}</strong>
                              <KeyValues
                                items={(["A", "B", "C"] as const).map((k) => ({
                                  label: `Trader ${k}`,
                                  value: g.values[k],
                                }))}
                              />
                              <p className={s.note}>{g.effect}</p>
                            </li>
                          ))}
                        </ul>
                      </div>
                    ) : null}
                    <div>
                      <h3 className={s.sectionTitle}>{m.traders.commonConditions}</h3>
                      <KeyValues
                        items={c.common_conditions.map((x) => ({ label: x.label, value: x.value }))}
                      />
                    </div>
                    <div>
                      <h3 className={s.sectionTitle}>{m.traders.mandateDiffs}</h3>
                      {c.mandate_differences.length === 0 ? (
                        <p className={s.note}>{m.traders.noMandateDiff}</p>
                      ) : (
                        <ul>
                          {c.mandate_differences.map((d) => (
                            <li key={d}>{d}</li>
                          ))}
                        </ul>
                      )}
                    </div>
                  </div>
                </Panel>
              )}
            </Loaded>
          </div>
        </div>
      )}
    </>
  );
}
