import { getRouteApi, Link } from "@tanstack/react-router";
import { Check, ShieldAlert, X } from "lucide-react";
import { useMemo } from "react";
import { OriginBadge, Tag, UntrustedTag } from "@/components/Badges";
import { type Column, DataTable } from "@/components/DataTable";
import { Amount, Percent, Time } from "@/components/Figures";
import { EmptyState, Loaded, Meter, PageHeader, Panel } from "@/components/Panel";
import { useCalendar, useNews, useRegimes, useSources } from "@/data/hooks";
import type { CalendarItem, SourceView } from "@/domain/types";
import { useI18n } from "@/i18n";
import { toNumberForGeometry } from "@/lib/decimal";
import i from "./intelligence.module.css";
import s from "./screens.module.css";

const routeApi = getRouteApi("/intelligence");
const RIGHTS = [
  "automated_collection",
  "algorithmic_use",
  "trading_decision",
  "storage",
  "send_to_ai_provider",
  "model_training",
] as const;

function News() {
  const { m } = useI18n();
  const search = routeApi.useSearch();
  const navigate = routeApi.useNavigate();
  const query = useNews();
  return (
    <Loaded query={query} rows={8}>
      {(items, meta) => {
        const symbols = [...new Set(items.flatMap((n) => n.symbols))].sort();
        const shown = search.symbol ? items.filter((n) => n.symbols.includes(search.symbol ?? "")) : items;
        return (
          <Panel
            title={
              <>
                {m.intelligence.news} <span className={s.count}>{shown.length}</span>
              </>
            }
            origin={meta.data_origin}
            asOf={meta.as_of}
            flush
            actions={
              <label className={s.toolbar}>
                <span className="visually-hidden">{m.common.symbol}</span>
                <select
                  className={s.select}
                  value={search.symbol ?? ""}
                  onChange={(e) => void navigate({ search: { symbol: e.target.value || undefined } })}
                >
                  <option value="">Tous les symboles</option>
                  {symbols.map((sym) => (
                    <option key={sym} value={sym}>
                      {sym}
                    </option>
                  ))}
                </select>
              </label>
            }
          >
            <p className={i.banner}>
              <ShieldAlert size={15} aria-hidden="true" />
              {m.intelligence.untrustedNote}
            </p>
            {shown.length === 0 ? (
              <EmptyState title={m.intelligence.noNews} />
            ) : (
              <ul className={s.list}>
                {shown.map((n) => (
                  <li key={n.item_id} className={i.news}>
                    <div className={i.newsHead}>
                      <Time at={n.published_at} date={false} />
                      <span className="mono faint">{n.source_id}</span>
                      <span className={i.newsTags}>
                        {n.quarantined ? <Tag tone="warning">{m.intelligence.quarantine}</Tag> : null}
                        <UntrustedTag />
                      </span>
                    </div>
                    <strong className={i.newsTitle}>{n.title}</strong>
                    <p className={s.listText}>{n.summary}</p>
                    <div className={i.symbols}>
                      {n.symbols.map((sym) => (
                        <Link
                          key={sym}
                          to="/intelligence"
                          search={{ symbol: sym }}
                          className={i.symbol}
                          aria-current={search.symbol === sym ? "true" : undefined}
                        >
                          {sym}
                        </Link>
                      ))}
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </Panel>
        );
      }}
    </Loaded>
  );
}

function Calendar() {
  const { m } = useI18n();
  const query = useCalendar();
  const columns = useMemo<Column<CalendarItem>[]>(
    () => [
      {
        id: "time",
        header: "UTC",
        cell: (c) => <Time at={c.time_utc} date={false} />,
        sortValue: (c) => c.time_utc,
      },
      {
        id: "name",
        header: "Indicateur",
        cell: (c) => (
          <span className={i.wrap}>
            <span className="mono">{c.currency}</span> {c.name}
          </span>
        ),
        sortValue: (c) => c.currency,
      },
      {
        id: "impact",
        header: m.intelligence.impact,
        cell: (c) => (
          <Tag tone={c.importance === "HIGH" ? "warning" : c.importance === "MODERATE" ? "neutral" : "muted"}>
            {c.importance === "HIGH" ? "Forte" : c.importance === "MODERATE" ? "Moyenne" : "Faible"}
          </Tag>
        ),
        sortValue: (c) => ({ HIGH: 3, MODERATE: 2, LOW: 1 })[c.importance],
      },
      {
        id: "values",
        header: `${m.intelligence.actual} (${m.intelligence.forecast.toLowerCase()} / ${m.intelligence.previous.toLowerCase()})`,
        cell: (c) => (
          <span className={i.values}>
            <strong className="num">{c.actual ?? "—"}</strong>
            <span className="faint">
              {c.forecast ?? "—"} / {c.previous ?? "—"}
            </span>
          </span>
        ),
        align: "end",
      },
    ],
    [m],
  );
  return (
    <Loaded query={query} rows={6}>
      {(items, meta) => (
        <Panel title={m.intelligence.calendar} origin={meta.data_origin} asOf={meta.as_of} flush>
          <DataTable
            rows={items}
            columns={columns}
            rowKey={(c) => c.event_id}
            caption={m.intelligence.calendar}
            initialSort={{ id: "time", direction: "asc" }}
          />
        </Panel>
      )}
    </Loaded>
  );
}

function Regimes() {
  const { m } = useI18n();
  const query = useRegimes();
  return (
    <Loaded query={query} rows={5}>
      {(items, meta) => (
        <Panel title={m.intelligence.regimes} origin={meta.data_origin} asOf={meta.as_of}>
          <div className={s.stack}>
            {items.map((r) => (
              <div key={r.symbol} className={i.regime}>
                <Meter
                  tone="neutral"
                  label={
                    <span className={i.regimeLabel}>
                      <strong className="mono">{r.symbol}</strong> {r.regime}
                    </span>
                  }
                  fraction={toNumberForGeometry(r.confidence)}
                  valueText={
                    <>
                      {m.intelligence.confidence} <Percent value={r.confidence} digits={0} />
                    </>
                  }
                />
                <span className={i.regimeMeta}>
                  {m.intelligence.validUntil} <Time at={r.valid_until} date={false} />
                  <OriginBadge origin={r.data_origin} />
                </span>
              </div>
            ))}
          </div>
        </Panel>
      )}
    </Loaded>
  );
}

function Rights({ rights }: { rights: SourceView["rights"] }) {
  const { m } = useI18n();
  return (
    <ul className={i.rights} aria-label={m.intelligence.rights}>
      {RIGHTS.map((key) => (
        <li key={key} className={i.right} data-granted={rights[key] || undefined}>
          {rights[key] ? <Check size={12} aria-hidden="true" /> : <X size={12} aria-hidden="true" />}
          <span>
            {m.intelligence.rightsLabels[key]}
            <span className="visually-hidden">{rights[key] ? " : autorisé" : " : interdit"}</span>
          </span>
        </li>
      ))}
    </ul>
  );
}

function Sources() {
  const { m } = useI18n();
  const query = useSources();
  const columns = useMemo<Column<SourceView>[]>(
    () => [
      {
        id: "name",
        header: m.common.source,
        cell: (src) => (
          <span className={i.sourceName}>
            <span>{src.name}</span>
            <span className="faint">
              {src.kind} · {src.access}
            </span>
          </span>
        ),
        sortValue: (src) => src.name,
      },
      {
        id: "status",
        header: m.common.status,
        cell: (src) => (
          <Tag tone={src.status === "ACTIVE" ? "good" : src.status === "SUSPENDED" ? "warning" : "muted"}>
            {
              { CANDIDATE: "Candidate", ACTIVE: "Active", SUSPENDED: "Suspendue", RETIRED: "Retirée" }[
                src.status
              ]
            }
          </Tag>
        ),
        sortValue: (src) => src.status,
      },
      {
        id: "rights",
        header: m.intelligence.rights,
        cell: (src) => <Rights rights={src.rights} />,
        priority: "low",
      },
      {
        id: "cost",
        header: m.intelligence.monthlyCost,
        cell: (src) => <Amount value={src.cost_monthly_usd} unit="USD" />,
        sortValue: (src) => src.cost_monthly_usd,
        align: "end",
      },
      {
        id: "contribution",
        header: m.intelligence.contribution,
        cell: (src) =>
          src.contribution ? (
            <span className={i.contribution}>
              <span>
                <Amount
                  value={src.contribution.delta_net_r_per_decision}
                  digits={3}
                  signed
                  unit="R/décision"
                />
              </span>
              <span className="faint">
                p <Amount value={src.contribution.p_value} digits={2} /> · {src.contribution.trading_days}{" "}
                jours
              </span>
            </span>
          ) : (
            <span className="faint">Non mesuré</span>
          ),
        sortValue: (src) => src.contribution?.delta_net_r_per_decision ?? null,
        align: "end",
      },
      {
        id: "reco",
        header: "Recommandation",
        cell: (src) =>
          src.contribution ? (
            <Tag
              tone={
                src.contribution.recommendation === "KEEP"
                  ? "good"
                  : src.contribution.recommendation === "CANCEL"
                    ? "critical"
                    : "warning"
              }
            >
              {m.intelligence.recommendation[src.contribution.recommendation]}
            </Tag>
          ) : (
            <span className="faint">—</span>
          ),
      },
    ],
    [m],
  );
  return (
    <Loaded query={query} rows={5}>
      {(items, meta) => (
        <Panel title={m.intelligence.sources} origin={meta.data_origin} asOf={meta.as_of} flush>
          <DataTable
            rows={items}
            columns={columns}
            rowKey={(src) => src.source_id}
            caption={m.intelligence.sources}
          />
          <p className={`${s.note} ${i.footNote}`}>
            Une recommandation reste une proposition : l'abonnement ne se résilie ni ne se souscrit depuis
            l'interface.
          </p>
        </Panel>
      )}
    </Loaded>
  );
}

export function IntelligenceScreen() {
  const { m } = useI18n();
  return (
    <>
      <PageHeader title={m.intelligence.title} />
      <div className={s.grid}>
        <div className={s.span7}>
          <News />
        </div>
        <div className={`${s.span5} ${s.stack}`}>
          <Regimes />
          <Calendar />
        </div>
        <div className={s.span12}>
          <Sources />
        </div>
      </div>
    </>
  );
}
