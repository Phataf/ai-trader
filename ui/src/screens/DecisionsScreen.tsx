import { getRouteApi, Link } from "@tanstack/react-router";
import { Check, Cpu, MessagesSquare, X } from "lucide-react";
import { OriginBadge, Tag, TraderTag, UntrustedTag } from "@/components/Badges";
import { ControlChain } from "@/components/ControlChain";
import { Amount, EvidenceValue, Exact, Percent, Time } from "@/components/Figures";
import { EmptyState, KeyValues, Loaded, PageHeader, Panel } from "@/components/Panel";
import { useDecision, useDecisions } from "@/data/hooks";
import type { DecisionDetail, DecisionOutcome, DecisionSummary } from "@/domain/types";
import { useI18n } from "@/i18n";
import d from "./decisions.module.css";
import s from "./screens.module.css";

const routeApi = getRouteApi("/decisions");
const OUTCOMES: DecisionOutcome[] = ["EXECUTED", "REFUSED_RISK", "REFUSED_COMPLIANCE", "NO_TRADE", "UNKNOWN"];

function outcomeTone(outcome: DecisionOutcome): "good" | "critical" | "muted" | "warning" {
  if (outcome === "EXECUTED") return "good";
  if (outcome === "REFUSED_RISK" || outcome === "REFUSED_COMPLIANCE") return "critical";
  if (outcome === "UNKNOWN") return "warning";
  return "muted";
}

function DecisionList({ items, selected }: { items: DecisionSummary[]; selected?: string }) {
  const { m } = useI18n();
  if (items.length === 0) return <EmptyState title={m.decisions.empty} />;
  return (
    <ul className={d.list}>
      {items.map((item) => (
        <li key={item.decision_id}>
          <Link
            to="/decisions"
            search={(prev) => ({ ...prev, id: item.decision_id })}
            className={d.item}
            aria-current={item.decision_id === selected ? "true" : undefined}
            data-selected={item.decision_id === selected || undefined}
          >
            <span className={d.itemHead}>
              <TraderTag trader={item.trader} withName={false} />
              <strong>{item.symbol}</strong>
              {item.side ? <span className={s.sub}>{m.common.side[item.side]}</span> : null}
              <span className={d.itemTime}>
                <Time at={item.at} date={false} />
              </span>
            </span>
            <span className={d.itemHeadline}>{item.headline}</span>
            <span className={d.itemFoot}>
              <Tag tone={outcomeTone(item.outcome)}>{m.decisions.outcomes[item.outcome]}</Tag>
              <ControlChain chain={item.chain} compact />
            </span>
          </Link>
        </li>
      ))}
    </ul>
  );
}

function Detail({ detail, asOf }: { detail: DecisionDetail; asOf: string }) {
  const { m } = useI18n();
  const risk = detail.checks.filter((c) => c.engine === "RISK");
  const compliance = detail.checks.filter((c) => c.engine === "COMPLIANCE");
  return (
    <Panel
      title={
        <span className={d.detailTitle}>
          <span className="mono">{detail.decision_id}</span>
          <TraderTag trader={detail.trader} />
          <span>
            {detail.symbol}
            {detail.side ? ` · ${m.common.side[detail.side]}` : ""}
          </span>
        </span>
      }
      origin="SIMULATED"
      asOf={asOf}
      flush
      actions={<Tag tone={outcomeTone(detail.outcome)}>{m.decisions.outcomes[detail.outcome]}</Tag>}
    >
      <div className={s.section}>
        <h3 className={s.sectionTitle}>{m.chain.title}</h3>
        <ControlChain chain={detail.chain} />
      </div>

      <div className={s.section}>
        <h3 className={s.sectionTitle}>{m.decisions.rationale}</h3>
        <div className={s.prose}>
          {detail.rationale.map((p) => (
            <p key={p.slice(0, 40)}>{p}</p>
          ))}
        </div>
        <div className={s.toolbar}>
          <span className={s.sub}>
            {m.approach[detail.approach]} · <span className="mono">{detail.strategy_id}</span> ·{" "}
            <Time at={detail.at} seconds />
          </span>
          {detail.confidence ? (
            <span className={s.sub}>
              {m.decisions.confidence} : <Percent value={detail.confidence} digits={0} />
            </span>
          ) : null}
        </div>
      </div>

      {detail.intent.entry ? (
        <div className={s.section}>
          <h3 className={s.sectionTitle}>{m.decisions.intent}</h3>
          <div className={s.figureGrid}>
            <span className={s.figure}>
              <span className={s.cellLabel}>{m.trading.entry}</span>
              <Exact value={detail.intent.entry} />
            </span>
            <span className={s.figure}>
              <span className={s.cellLabel}>{m.trading.stop}</span>
              <Exact value={detail.intent.stop} />
            </span>
            <span className={s.figure}>
              <span className={s.cellLabel}>{m.trading.target}</span>
              <Exact value={detail.intent.target} />
            </span>
            <span className={s.figure}>
              <span className={s.cellLabel}>{m.trading.volume}</span>
              <Exact value={detail.intent.volume_lots} />
            </span>
            <span className={s.figure}>
              <span className={s.cellLabel}>{m.decisions.riskAmount}</span>
              <span>
                <Amount value={detail.intent.risk_amount} unit="USD" /> ·{" "}
                <Percent value={detail.intent.risk_fraction} digits={2} />
              </span>
            </span>
          </div>
        </div>
      ) : null}

      <div className={s.section}>
        <h3 className={s.sectionTitle}>{m.decisions.evidence}</h3>
        <ul className={s.evidence}>
          {detail.evidence.map((e) => (
            <li key={e.label} className={s.evidenceItem}>
              <span>{e.label}</span>
              <EvidenceValue value={e.value} className={s.evidenceValue} />
              <span className={s.evidenceMeta}>
                {e.source}
                <OriginBadge origin={e.data_origin} />
                {e.untrusted ? <UntrustedTag /> : null}
              </span>
            </li>
          ))}
        </ul>
      </div>

      <div className={s.section}>
        <h3 className={s.sectionTitle}>{m.decisions.checks}</h3>
        {detail.checks.length === 0 ? (
          <p className={s.note}>Aucune intention transmise : rien n'a été soumis au contrôle.</p>
        ) : (
          <div className={d.checks}>
            {[
              { title: "Risk Engine", rows: risk },
              { title: "Compliance Engine", rows: compliance },
            ].map((group) => (
              <div key={group.title}>
                <span className={s.cellLabel}>{group.title}</span>
                {group.rows.map((c) => (
                  <div key={c.rule_id} className={s.checkRow}>
                    {c.passed ? (
                      <Check size={14} className={s.ok} aria-label={m.decisions.passed} />
                    ) : (
                      <X size={14} className={s.ko} aria-label={m.decisions.failed} />
                    )}
                    <span className="mono">{c.rule_id}</span>
                    <span className={c.passed ? undefined : s.ko}>{c.detail}</span>
                  </div>
                ))}
              </div>
            ))}
          </div>
        )}
      </div>

      <div className={s.section}>
        <h3 className={s.sectionTitle}>{m.decisions.models}</h3>
        {detail.models.length === 0 ? (
          <p className={s.note}>{m.decisions.noModel}</p>
        ) : (
          detail.models.map((model) => (
            <div key={model.model_ref} className={d.model}>
              <Cpu size={15} aria-hidden="true" />
              <span className="mono">{model.model_ref}</span>
              <span className={s.sub}>
                {model.provider} · rôle {model.role}
              </span>
              <span className={d.modelFigures}>
                <span>
                  {m.decisions.tokens}{" "}
                  <span className="num">
                    {(model.input_tokens + model.output_tokens).toLocaleString("fr-FR")}
                  </span>
                </span>
                <span>
                  {m.decisions.cost} <Amount value={model.cost_usd} digits={4} unit="USD" />
                </span>
                <span>
                  {m.decisions.latency}{" "}
                  <span className="num">
                    {(model.latency_ms / 1000).toLocaleString("fr-FR", { maximumFractionDigits: 2 })} s
                  </span>
                </span>
              </span>
            </div>
          ))
        )}
      </div>

      <div className={s.section}>
        <h3 className={s.sectionTitle}>
          {m.decisions.command} et {m.decisions.fill.toLowerCase()}
        </h3>
        <KeyValues
          items={[
            {
              label: m.decisions.commandId,
              value: detail.command_id ? (
                <span className="mono">{detail.command_id}</span>
              ) : (
                <span className="faint">aucune commande</span>
              ),
            },
            {
              label: m.decisions.fill,
              value: detail.execution ? (
                <Exact value={detail.execution.price} />
              ) : (
                <span className="faint">—</span>
              ),
            },
            {
              label: m.decisions.slippage,
              value: detail.execution ? (
                <span className="num">{detail.execution.slippage_points} points</span>
              ) : (
                <span className="faint">—</span>
              ),
            },
            {
              label: m.trading.ticket,
              value: detail.execution ? (
                <span className="mono">{detail.execution.ticket}</span>
              ) : (
                <span className="faint">—</span>
              ),
            },
          ]}
        />
        <div>
          <Link to="/conversation" className={s.linkButton}>
            <MessagesSquare size={14} aria-hidden="true" />
            {m.decisions.askAgent}
          </Link>
        </div>
      </div>
    </Panel>
  );
}

export function DecisionsScreen() {
  const { m } = useI18n();
  const search = routeApi.useSearch();
  const navigate = routeApi.useNavigate();
  const list = useDecisions();
  const filtered = (items: DecisionSummary[]) =>
    items.filter(
      (i) =>
        (!search.trader || i.trader === search.trader) && (!search.outcome || i.outcome === search.outcome),
    );
  const selectedId = search.id ?? (list.data ? filtered(list.data.data)[0]?.decision_id : undefined);
  const detail = useDecision(selectedId);

  return (
    <>
      <PageHeader title={m.decisions.title}>
        <label className={s.toolbar}>
          <span className={s.toolbarLabel}>{m.common.trader}</span>
          <select
            className={s.select}
            value={search.trader ?? ""}
            onChange={(e) =>
              void navigate({ search: (p) => ({ ...p, trader: e.target.value || undefined, id: undefined }) })
            }
          >
            <option value="">{m.common.all}</option>
            <option value="trader-a">Trader A</option>
            <option value="trader-b">Trader B</option>
            <option value="trader-c">Trader C</option>
          </select>
        </label>
        <label className={s.toolbar}>
          <span className={s.toolbarLabel}>{m.decisions.outcome}</span>
          <select
            className={s.select}
            value={search.outcome ?? ""}
            onChange={(e) =>
              void navigate({
                search: (p) => ({ ...p, outcome: e.target.value || undefined, id: undefined }),
              })
            }
          >
            <option value="">{m.common.all}</option>
            {OUTCOMES.map((o) => (
              <option key={o} value={o}>
                {m.decisions.outcomes[o]}
              </option>
            ))}
          </select>
        </label>
      </PageHeader>
      <div className={s.split}>
        <Loaded query={list} rows={10}>
          {(items, meta) => (
            <Panel
              title={
                <>
                  {m.decisions.title} <span className={s.count}>{filtered(items).length}</span>
                </>
              }
              origin={meta.data_origin}
              flush
            >
              <DecisionList items={filtered(items)} selected={selectedId} />
            </Panel>
          )}
        </Loaded>
        <div className={s.sticky}>
          <Loaded query={detail} rows={12}>
            {(value, meta) =>
              value ? (
                <Detail detail={value} asOf={meta.as_of} />
              ) : (
                <Panel title={m.decisions.title}>
                  <EmptyState title={m.decisions.select} />
                </Panel>
              )
            }
          </Loaded>
        </div>
      </div>
    </>
  );
}
