import { getRouteApi, Link } from "@tanstack/react-router";
import { useCallback, useMemo } from "react";
import { Tab, TabList, TabPanel, Tabs } from "react-aria-components";
import { Tag, TraderTag } from "@/components/Badges";
import { BarChart } from "@/components/charts/SvgCharts";
import { type CandleSpec, TimeChart } from "@/components/charts/TimeChart";
import { type Column, DataTable } from "@/components/DataTable";
import { Amount, Exact, Percent, Time } from "@/components/Figures";
import { EmptyState, KeyValues, Loaded, PageHeader, Panel } from "@/components/Panel";
import { useCandles, useDeals, useLedger, usePositions } from "@/data/hooks";
import type { DealRow, Position, TraderId } from "@/domain/types";
import { useI18n } from "@/i18n";
import { formatAmount, formatExact } from "@/lib/decimal";
import { formatDay, formatElapsed } from "@/lib/time";
import s from "./screens.module.css";

const routeApi = getRouteApi("/trading");
const TRADER_IDS: TraderId[] = ["trader-a", "trader-b", "trader-c"];

function TraderFilter({
  value,
  onChange,
}: {
  value: string | undefined;
  onChange: (v: string | undefined) => void;
}) {
  const { m } = useI18n();
  return (
    <label className={s.toolbar}>
      <span className={s.toolbarLabel}>{m.common.trader}</span>
      <select
        className={s.select}
        value={value ?? ""}
        onChange={(e) => onChange(e.target.value || undefined)}
      >
        <option value="">{m.common.all}</option>
        {TRADER_IDS.map((t) => (
          <option key={t} value={t}>
            Trader {t.slice(-1).toUpperCase()}
          </option>
        ))}
      </select>
    </label>
  );
}

function PositionChart({ position }: { position: Position }) {
  const { m, locale } = useI18n();
  const candles = useCandles(position.symbol);
  const format = useCallback((v: string) => formatExact(v, locale), [locale]);
  return (
    <Loaded query={candles} rows={6}>
      {(points, meta) => (
        <ChartBody
          position={position}
          points={points}
          format={format}
          asOf={meta.as_of}
          label={m.trading.chart}
        />
      )}
    </Loaded>
  );
}

function ChartBody({
  position,
  points,
  format,
  label,
}: {
  position: Position;
  points: CandleSpec["points"];
  format: (v: string) => string;
  asOf: string;
  label: string;
}) {
  const { m } = useI18n();
  const spec = useMemo<CandleSpec>(
    () => ({
      label: position.symbol,
      points,
      priceLines: [
        { price: position.entry, label: m.trading.entry, tone: "accent" },
        { price: position.stop, label: m.trading.stop, tone: "neg" },
        { price: position.last_price, label: m.trading.lastPrice, tone: "neutral" },
        ...(position.target
          ? [{ price: position.target, label: m.trading.target, tone: "pos" as const }]
          : []),
      ],
    }),
    [position, points, m],
  );
  return (
    <TimeChart
      candles={spec}
      height={300}
      format={format}
      summary={`${label} ${position.symbol} M15, ${points.length} bougies. Dernier prix ${format(position.last_price)}, entrée ${format(position.entry)}, stop serveur ${format(position.stop)}${position.target ? `, objectif ${format(position.target)}` : ""}.`}
    />
  );
}

function PositionsTab({ trader, ticket }: { trader?: string; ticket?: string }) {
  const { m } = useI18n();
  const navigate = routeApi.useNavigate();
  const query = usePositions();
  const columns = useMemo<Column<Position>[]>(
    () => [
      {
        id: "trader",
        header: m.common.trader,
        cell: (p) => <TraderTag trader={p.trader} withName={false} />,
        sortValue: (p) => p.trader,
        width: "56px",
      },
      {
        id: "symbol",
        header: m.common.symbol,
        cell: (p) => <strong>{p.symbol}</strong>,
        sortValue: (p) => p.symbol,
      },
      {
        id: "side",
        header: "Sens",
        cell: (p) => <Tag tone={p.side === "BUY" ? "good" : "critical"}>{m.common.side[p.side]}</Tag>,
        sortValue: (p) => p.side,
      },
      {
        id: "volume",
        header: m.trading.volume,
        cell: (p) => <Exact value={p.volume_lots} />,
        sortValue: (p) => p.volume_lots,
        align: "end",
        priority: "low",
      },
      {
        id: "entry",
        header: m.trading.entry,
        cell: (p) => <Exact value={p.entry} />,
        align: "end",
        priority: "low",
      },
      { id: "stop", header: m.trading.stop, cell: (p) => <Exact value={p.stop} />, align: "end" },
      {
        id: "last",
        header: m.trading.lastPrice,
        cell: (p) => <Exact value={p.last_price} />,
        align: "end",
        priority: "low",
      },
      {
        id: "unrealized",
        header: `${m.trading.unrealized} (USD)`,
        cell: (p) => <Amount value={p.unrealized} signed />,
        sortValue: (p) => p.unrealized,
        align: "end",
      },
      {
        id: "r",
        header: m.trading.rNow,
        cell: (p) => <Amount value={p.r_now} signed />,
        sortValue: (p) => p.r_now,
        align: "end",
      },
      {
        id: "opened",
        header: m.trading.openedAt,
        cell: (p) => <Time at={p.opened_at} />,
        sortValue: (p) => p.opened_at,
        priority: "low",
      },
    ],
    [m],
  );
  return (
    <Loaded query={query} rows={6}>
      {(all, meta) => {
        const rows = trader ? all.filter((p) => p.trader === trader) : all;
        const selected = rows.find((p) => p.ticket === ticket) ?? rows[0];
        return (
          <div className={s.grid}>
            <div className={s.span12}>
              <Panel title={m.trading.positions} origin={meta.data_origin} asOf={meta.as_of} flush>
                <DataTable
                  rows={rows}
                  columns={columns}
                  rowKey={(p) => p.ticket}
                  caption={m.trading.positions}
                  selectedKey={selected?.ticket ?? null}
                  onRowAction={(p) =>
                    void navigate({ search: (prev) => ({ ...prev, ticket: p.ticket }), replace: true })
                  }
                  initialSort={{ id: "opened", direction: "desc" }}
                  empty={<EmptyState title={m.trading.noPositions} />}
                />
              </Panel>
            </div>
            {selected ? (
              <>
                <div className={s.span8}>
                  <Panel
                    title={
                      <>
                        {selected.symbol} · {m.common.side[selected.side]} ·{" "}
                        <span className="mono">#{selected.ticket}</span>
                      </>
                    }
                    origin={meta.data_origin}
                    asOf={meta.as_of}
                  >
                    <PositionChart position={selected} />
                  </Panel>
                </div>
                <div className={s.span4}>
                  <Panel title={m.common.details} origin={meta.data_origin} asOf={meta.as_of}>
                    <KeyValues
                      items={[
                        { label: m.common.trader, value: <TraderTag trader={selected.trader} /> },
                        { label: m.trading.entry, value: <Exact value={selected.entry} /> },
                        { label: m.trading.stop, value: <Exact value={selected.stop} /> },
                        { label: m.trading.target, value: <Exact value={selected.target} /> },
                        {
                          label: m.trading.unrealized,
                          value: <Amount value={selected.unrealized} signed unit="USD" />,
                        },
                        {
                          label: m.trading.duration,
                          value: <span className="num">{formatElapsed(selected.opened_at, meta.as_of)}</span>,
                        },
                        {
                          label: m.trading.decision,
                          value: (
                            <Link
                              to="/decisions"
                              search={{ id: selected.decision_id }}
                              className={s.linkButton}
                            >
                              {selected.decision_id}
                            </Link>
                          ),
                        },
                      ]}
                    />
                  </Panel>
                </div>
              </>
            ) : (
              <div className={s.span12}>
                <Panel title={m.trading.chart}>
                  <EmptyState title={m.trading.noSelection} />
                </Panel>
              </div>
            )}
          </div>
        );
      }}
    </Loaded>
  );
}

function OrdersTab({ trader }: { trader?: string }) {
  const { m } = useI18n();
  const query = useDeals();
  const columns = useMemo<Column<DealRow>[]>(
    () => [
      {
        id: "at",
        header: m.trading.executedAt,
        cell: (d) => <Time at={d.executed_at} />,
        sortValue: (d) => d.executed_at,
      },
      {
        id: "trader",
        header: m.common.trader,
        cell: (d) => <TraderTag trader={d.trader} withName={false} />,
        sortValue: (d) => d.trader,
      },
      {
        id: "ticket",
        header: m.trading.deal,
        cell: (d) => <span className="mono">{d.deal_ticket}</span>,
        priority: "low",
      },
      { id: "symbol", header: m.common.symbol, cell: (d) => d.symbol, sortValue: (d) => d.symbol },
      { id: "entry", header: m.trading.kind, cell: (d) => (d.entry === "IN" ? "Ouverture" : "Clôture") },
      { id: "side", header: "Sens", cell: (d) => m.common.side[d.side], priority: "low" },
      {
        id: "volume",
        header: m.trading.volume,
        cell: (d) => <Exact value={d.volume_lots} />,
        align: "end",
        priority: "low",
      },
      { id: "price", header: m.trading.price, cell: (d) => <Exact value={d.price} />, align: "end" },
      {
        id: "profit",
        header: `${m.trading.profit} (USD)`,
        cell: (d) =>
          d.entry === "OUT" ? <Amount value={d.profit} signed /> : <span className="faint">—</span>,
        sortValue: (d) => (d.entry === "OUT" ? d.profit : null),
        align: "end",
      },
      {
        id: "swap",
        header: m.trading.swap,
        cell: (d) => <Amount value={d.swap} signed />,
        align: "end",
        priority: "low",
      },
      {
        id: "origin",
        header: m.trading.origin,
        cell: (d) => (
          <Tag tone={d.origin === "GUARDIAN" ? "warning" : "muted"}>
            {d.origin === "GUARDIAN" ? "Gardien" : "Passerelle"}
          </Tag>
        ),
        priority: "low",
      },
    ],
    [m],
  );
  return (
    <Loaded query={query}>
      {(all, meta) => (
        <Panel title={m.trading.orders} origin={meta.data_origin} asOf={meta.as_of} flush>
          <DataTable
            rows={trader ? all.filter((d) => d.trader === trader) : all}
            columns={columns}
            rowKey={(d) => d.deal_ticket}
            caption={m.trading.orders}
            initialSort={{ id: "at", direction: "desc" }}
            empty={<EmptyState title={m.common.noResultFiltered} />}
          />
        </Panel>
      )}
    </Loaded>
  );
}

function PerformanceTab({ trader }: { trader: TraderId }) {
  const { m, locale } = useI18n();
  const query = useLedger(trader);
  return (
    <Loaded query={query} rows={10}>
      {(l, meta) => (
        <div className={s.grid}>
          <div className={`${s.span5} ${s.stack}`}>
            <Panel
              title={
                <>
                  {m.trading.ledger} · <TraderTag trader={trader} />
                </>
              }
              origin={meta.data_origin}
              asOf={meta.as_of}
            >
              <p className={s.note} style={{ marginBottom: 8 }}>
                {m.trading.ledgerHint}
              </p>
              <KeyValues
                items={[
                  { label: m.trading.balance, value: <Amount value={l.balance} unit="USD" /> },
                  { label: m.trading.equity, value: <Amount value={l.equity} unit="USD" /> },
                  { label: m.trading.realized, value: <Amount value={l.realized} signed /> },
                  { label: m.trading.unrealized, value: <Amount value={l.unrealized} signed /> },
                  { label: m.trading.commission, value: <Amount value={l.commission} signed /> },
                  { label: m.trading.swap, value: <Amount value={l.swap} signed /> },
                  { label: m.trading.fee, value: <Amount value={l.fee} signed /> },
                  { label: m.trading.manualFlows, value: <Amount value={l.manual_flows} /> },
                  { label: m.trading.available, value: <Amount value={l.available} /> },
                  { label: m.trading.reserve, value: <Amount value={l.reserve} /> },
                  { label: m.trading.sizingCapital, value: <Amount value={l.sizing_capital} unit="USD" /> },
                ]}
              />
            </Panel>
          </div>
          <div className={`${s.span7} ${s.stack}`}>
            <Panel title={m.trading.dailyResults} origin={meta.data_origin} asOf={meta.as_of}>
              <BarChart
                diverging
                title={`${m.trading.dailyResults}, USD`}
                data={l.daily.map((d) => ({
                  key: d.day,
                  label: formatDay(d.day, locale).replace(/ \d{4}$/, ""),
                  value: d.result,
                  display: `${formatAmount(d.result, { signed: true, locale })} USD`,
                }))}
              />
            </Panel>
            <Panel title={m.trading.targets} origin={meta.data_origin}>
              <p className={s.note} style={{ marginBottom: 8 }}>
                {m.trading.targetsHint} {m.trading.cycle} : {m.trading.continuous.toLowerCase()}, depuis le{" "}
                <Time at={l.cycle_started_at} />.
              </p>
              <KeyValues
                items={l.targets.map((t) => ({
                  label: <Percent value={t.threshold_fraction} digits={0} signed />,
                  value: t.reached_at ? (
                    <Tag tone="good">
                      {m.trading.reached} · <Time at={t.reached_at} />
                    </Tag>
                  ) : (
                    <span className="faint">{m.trading.notReached}</span>
                  ),
                }))}
              />
            </Panel>
          </div>
        </div>
      )}
    </Loaded>
  );
}

export function TradingScreen() {
  const { m } = useI18n();
  const search = routeApi.useSearch();
  const navigate = routeApi.useNavigate();
  const tab = search.tab ?? "positions";
  const perfTrader = (TRADER_IDS as string[]).includes(search.trader ?? "")
    ? (search.trader as TraderId)
    : "trader-a";

  return (
    <>
      <PageHeader title={m.trading.title}>
        <TraderFilter
          value={search.trader}
          onChange={(trader) => void navigate({ search: (prev) => ({ ...prev, trader, ticket: undefined }) })}
        />
      </PageHeader>
      <Tabs
        className={s.tabs}
        selectedKey={tab}
        onSelectionChange={(key) =>
          void navigate({
            search: (prev) => ({
              ...prev,
              tab: key === "positions" ? undefined : (key as "orders" | "performance"),
            }),
          })
        }
      >
        <TabList className={s.tabList} aria-label={m.trading.title}>
          <Tab id="positions" className={s.tab}>
            {m.trading.positions}
          </Tab>
          <Tab id="orders" className={s.tab}>
            {m.trading.orders}
          </Tab>
          <Tab id="performance" className={s.tab}>
            {m.trading.performance}
          </Tab>
        </TabList>
        <TabPanel id="positions">
          <PositionsTab trader={search.trader} ticket={search.ticket} />
        </TabPanel>
        <TabPanel id="orders">
          <OrdersTab trader={search.trader} />
        </TabPanel>
        <TabPanel id="performance">
          <PerformanceTab trader={perfTrader} />
        </TabPanel>
      </Tabs>
    </>
  );
}
