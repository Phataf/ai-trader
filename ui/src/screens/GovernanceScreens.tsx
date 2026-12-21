/**
 * Governance views: models, costs, risk, mandates, audit and system. Lower fidelity than the seven priority
 * screens but real: every figure comes from the data source with its provenance, and no action is simulated.
 */
import { FileSignature, KeyRound, Link2, Lock, ShieldCheck } from "lucide-react";
import { useMemo, useState } from "react";
import { OriginBadge, ServiceTag, SeverityTag, Tag, TraderTag } from "@/components/Badges";
import { type Column, DataTable } from "@/components/DataTable";
import { Amount, Exact, Percent, Time } from "@/components/Figures";
import { EmptyState, KeyValues, Loaded, Meter, PageHeader, Panel, PendingAction } from "@/components/Panel";
import {
  useAudit,
  useCosts,
  useDataSource,
  useMandates,
  useModels,
  useOverview,
  useRisk,
  useServices,
  useTraders,
} from "@/data/hooks";
import type { AuditEvent, CostLine, IncidentView, ModelView, SubscriptionView } from "@/domain/types";
import { useI18n } from "@/i18n";
import { formatAmount, signOf, toNumberForGeometry } from "@/lib/decimal";
import { MandatesHealth, RiskHealth } from "./GovernanceOperational";
import g from "./governance.module.css";
import { SystemHealth } from "./HealthOverview";
import { killSwitchText } from "./killSwitchText";
import s from "./screens.module.css";

/* ---------------------------------------------------------------- Models */

export function ModelsScreen() {
  const { m } = useI18n();
  const query = useModels();
  const columns = useMemo<Column<ModelView>[]>(
    () => [
      {
        id: "model",
        header: "Modèle",
        cell: (row) => (
          <span className={g.stacked}>
            <span className="mono">{row.model_ref}</span>
            <span className="faint">
              {row.provider} · {row.kind}
            </span>
          </span>
        ),
        sortValue: (row) => row.model_ref,
      },
      {
        id: "status",
        header: m.models.status,
        cell: (row) => (
          <Tag tone={row.status === "ACTIVE" ? "good" : row.status === "SHADOW" ? "accent" : "muted"}>
            {{ CANDIDATE: "Candidat", SHADOW: "En ombre", ACTIVE: "Actif", RETIRED: "Retiré" }[row.status]}
          </Tag>
        ),
        sortValue: (row) => row.status,
      },
      {
        id: "roles",
        header: m.models.roles,
        cell: (row) => <span className="mono">{row.roles.join(", ")}</span>,
        priority: "low",
      },
      {
        id: "budget",
        header: m.models.budget,
        cell: (row) =>
          signOf(row.monthly_budget_usd) === 0 ? (
            <span className="faint">Sans coût d'appel</span>
          ) : (
            <span className={g.meterCell}>
              <Meter
                label={<span className="visually-hidden">{row.model_ref}</span>}
                fraction={toNumberForGeometry(row.consumed_usd) / toNumberForGeometry(row.monthly_budget_usd)}
                valueText={
                  <>
                    <Amount value={row.consumed_usd} /> / <Amount value={row.monthly_budget_usd} unit="USD" />
                  </>
                }
              />
            </span>
          ),
        sortValue: (row) => row.consumed_usd,
      },
      {
        id: "calls",
        header: m.models.calls,
        cell: (row) => <span className="num">{row.calls.toLocaleString("fr-FR")}</span>,
        sortValue: (row) => row.calls,
        align: "end",
      },
      {
        id: "secret",
        header: m.models.secretRef,
        cell: (row) =>
          row.secret_ref ? (
            <span className={g.inline}>
              <KeyRound size={13} aria-hidden="true" />
              <span className="mono">{row.secret_ref}</span>
            </span>
          ) : (
            <span className="faint">aucune</span>
          ),
        priority: "low",
      },
    ],
    [m],
  );
  return (
    <>
      <PageHeader title={m.models.title} />
      <Loaded query={query} rows={6}>
        {(rows, meta) => (
          <Panel title={m.models.registry} origin={meta.data_origin} asOf={meta.as_of} flush>
            <DataTable
              rows={rows}
              columns={columns}
              rowKey={(row) => row.model_ref}
              caption={m.models.registry}
            />
            <div className={g.foot}>
              <p className={s.note}>{m.models.secretNote}</p>
              <p className={s.note}>{m.models.alertAt}.</p>
            </div>
          </Panel>
        )}
      </Loaded>
    </>
  );
}

/* ---------------------------------------------------------------- Costs */

function CostTable({ lines }: { lines: CostLine[] }) {
  const { m } = useI18n();
  const groups: { title: string; kinds: CostLine["kind"][] }[] = [
    { title: "Capital", kinds: ["capital"] },
    { title: "Résultat et charges", kinds: ["income", "expense", "net"] },
    { title: "Flux déclarés (hors performance)", kinds: ["flow"] },
  ];
  return (
    <table className={s.metricTable}>
      <caption className="visually-hidden">{m.costs.projectAccounting}</caption>
      <thead>
        <tr>
          <th scope="col">{m.costs.line}</th>
          <th scope="col" data-align="end">
            {m.costs.month}
          </th>
          <th scope="col" data-align="end">
            {m.costs.cumulative}
          </th>
        </tr>
      </thead>
      {groups.map((group) => (
        <tbody key={group.title}>
          <tr className={g.groupRow}>
            <th scope="rowgroup" colSpan={3}>
              {group.title}
            </th>
          </tr>
          {lines
            .filter((line) => group.kinds.includes(line.kind))
            .map((line) => {
              const signed = line.kind !== "capital" && line.kind !== "flow";
              return (
                <tr
                  key={line.line}
                  data-kind={line.kind}
                  className={line.kind === "net" ? g.netRow : undefined}
                >
                  <th scope="row">{line.line}</th>
                  <td data-align="end">
                    <Amount value={line.month} signed={signed} />
                  </td>
                  <td data-align="end">
                    <Amount value={line.cumulative} signed={signed} />
                  </td>
                </tr>
              );
            })}
        </tbody>
      ))}
    </table>
  );
}

export function CostsScreen() {
  const { m } = useI18n();
  const query = useCosts();
  const columns = useMemo<Column<SubscriptionView>[]>(
    () => [
      { id: "name", header: "Abonnement", cell: (row) => row.name, sortValue: (row) => row.name },
      { id: "category", header: "Catégorie", cell: (row) => row.category, sortValue: (row) => row.category },
      {
        id: "monthly",
        header: "Mensuel",
        cell: (row) => <Amount value={row.monthly_usd} unit="USD" />,
        sortValue: (row) => row.monthly_usd,
        align: "end",
      },
      {
        id: "renews",
        header: "Renouvellement",
        cell: (row) => <Time at={row.renews_at} />,
        sortValue: (row) => row.renews_at,
        priority: "low",
      },
      {
        id: "value",
        header: "Apport constaté",
        cell: (row) => <span className={s.sub}>{row.value_note}</span>,
        priority: "low",
      },
    ],
    [],
  );
  return (
    <>
      <PageHeader title={m.costs.title} />
      <Loaded query={query} rows={10}>
        {(data, meta) => (
          <div className={s.grid}>
            <div className={s.span6}>
              <Panel title={m.costs.projectAccounting} origin={meta.data_origin} asOf={meta.as_of} flush>
                <CostTable lines={data.lines} />
                <p className={`${s.note} ${g.foot}`}>{m.costs.depositsNote}</p>
              </Panel>
            </div>
            <div className={s.span6}>
              <Panel title={m.costs.subscriptions} origin={meta.data_origin} asOf={meta.as_of} flush>
                <DataTable
                  rows={data.subscriptions}
                  columns={columns}
                  rowKey={(row) => row.name}
                  caption={m.costs.subscriptions}
                />
              </Panel>
            </div>
          </div>
        )}
      </Loaded>
    </>
  );
}

/* ---------------------------------------------------------------- Risk */

/** Mode opérationnel : la route /risk de l'API locale ; maquette : les données fictives. */
export function RiskScreen() {
  const { info } = useDataSource();
  return info.mock ? <MockRiskScreen /> : <RiskHealth />;
}

function MockRiskScreen() {
  const { m } = useI18n();
  const risk = useRisk();
  const traders = useTraders();
  const columns = useMemo<Column<IncidentView>[]>(
    () => [
      {
        id: "id",
        header: "N°",
        cell: (row) => <span className="mono">{row.incident_id}</span>,
        sortValue: (row) => row.incident_id,
      },
      {
        id: "severity",
        header: "Gravité",
        cell: (row) => <SeverityTag severity={row.severity} />,
        sortValue: (row) => row.severity,
      },
      {
        id: "title",
        header: "Incident",
        cell: (row) => (
          <span className={g.stacked}>
            <span>{row.title}</span>
            <span className="faint">{row.summary}</span>
          </span>
        ),
      },
      {
        id: "opened",
        header: m.risk.opened,
        cell: (row) => <Time at={row.opened_at} />,
        sortValue: (row) => row.opened_at,
        priority: "low",
      },
      {
        id: "resolved",
        header: m.risk.resolved,
        cell: (row) => (row.resolved_at ? <Time at={row.resolved_at} /> : <Tag tone="warning">Ouvert</Tag>),
        sortValue: (row) => row.resolved_at ?? "9999",
      },
    ],
    [m],
  );
  return (
    <>
      <PageHeader title={m.risk.title} />
      <div className={s.grid}>
        <div className={s.span7}>
          <Loaded query={risk} rows={9}>
            {(data, meta) => {
              const limits = [...new Set(data.limits.map((l) => l.limit))];
              return (
                <Panel title={m.risk.limits} origin={meta.data_origin} asOf={meta.as_of}>
                  <div className={g.limits}>
                    {limits.map((limit) => (
                      <div key={limit} className={s.stack}>
                        <h3 className={s.sectionTitle}>{limit}</h3>
                        {data.limits
                          .filter((l) => l.limit === limit)
                          .map((l) => (
                            <Meter
                              key={l.trader}
                              label={<TraderTag trader={l.trader} />}
                              fraction={toNumberForGeometry(l.used) / toNumberForGeometry(l.max)}
                              valueText={
                                <span className="num">
                                  <Exact value={l.used} /> / <Exact value={l.max} />
                                  {l.unit ? ` ${l.unit}` : ""}
                                </span>
                              }
                            />
                          ))}
                      </div>
                    ))}
                  </div>
                </Panel>
              );
            }}
          </Loaded>
        </div>
        <div className={s.span5}>
          <Loaded query={traders} rows={4}>
            {(rows, meta) => (
              <Panel title={m.risk.lossBudgets} origin={meta.data_origin} asOf={meta.as_of}>
                <div className={s.stack}>
                  {rows.map((t) => (
                    <Meter
                      key={t.id}
                      label={<TraderTag trader={t.id} />}
                      fraction={
                        toNumberForGeometry(t.loss_budget_consumed) / toNumberForGeometry(t.loss_budget_total)
                      }
                      valueText={
                        <>
                          <Amount value={t.loss_budget_consumed} /> /{" "}
                          <Amount value={t.loss_budget_total} unit="USD" />
                        </>
                      }
                    />
                  ))}
                  <p className={s.note}>
                    Le budget de perte se compte en montant ; il ne se réinitialise ni à une échéance ni par
                    un dépôt.
                  </p>
                </div>
              </Panel>
            )}
          </Loaded>
        </div>
        <div className={s.span12}>
          <Loaded query={risk} rows={4}>
            {(data, meta) => (
              <Panel title={m.risk.incidents} origin={meta.data_origin} asOf={meta.as_of} flush>
                <DataTable
                  rows={data.incidents}
                  columns={columns}
                  rowKey={(row) => row.incident_id}
                  caption={m.risk.incidents}
                  initialSort={{ id: "opened", direction: "desc" }}
                  empty={<EmptyState title={m.risk.noIncident} />}
                />
              </Panel>
            )}
          </Loaded>
        </div>
      </div>
    </>
  );
}

/* ---------------------------------------------------------------- Mandates */

/** Mode opérationnel : la route /mandates de l'API locale ; maquette : les données fictives. */
export function MandatesScreen() {
  const { info } = useDataSource();
  return info.mock ? <MockMandatesScreen /> : <MandatesHealth />;
}

function MockMandatesScreen() {
  const { m, locale } = useI18n();
  const query = useMandates();
  return (
    <>
      <PageHeader title={m.mandates.title} />
      <p className={g.locked} role="note">
        <Lock size={15} aria-hidden="true" />
        {m.mandates.realLocked}
      </p>
      <Loaded query={query} rows={10}>
        {(data, meta) => (
          <div className={s.grid}>
            <div className={s.span12}>
              <Panel title={m.mandates.active} origin={meta.data_origin} asOf={meta.as_of}>
                <div className={g.mandates}>
                  {data.active.map((mandate) => (
                    <article
                      key={mandate.mandate_id}
                      className={g.mandate}
                      aria-label={`${mandate.mandate_id} v${mandate.version}`}
                    >
                      <header className={g.mandateHead}>
                        <TraderTag trader={mandate.trader} />
                        <span className="mono">
                          {mandate.mandate_id} · v{mandate.version}
                        </span>
                        <Tag tone="accent">Démo</Tag>
                      </header>
                      <KeyValues
                        items={[
                          {
                            label: m.common.account,
                            value: <span className="mono">{mandate.account_ref}</span>,
                          },
                          {
                            label: m.mandates.validity,
                            value: (
                              <span>
                                <Time at={mandate.valid_from} /> → <Time at={mandate.valid_until} />
                              </span>
                            ),
                          },
                          {
                            label: m.mandates.riskPerTrade,
                            value: <Percent value={mandate.risk_per_trade} digits={2} />,
                          },
                          {
                            label: m.mandates.maxPositions,
                            value: <span className="num">{mandate.max_positions}</span>,
                          },
                          {
                            label: m.mandates.tradesPerDay,
                            value: <span className="num">{mandate.max_trades_per_day}</span>,
                          },
                          {
                            label: m.mandates.capitalFloor,
                            value: <Amount value={mandate.capital_floor} unit="USD" />,
                          },
                          {
                            label: "Budget de perte",
                            value: <Amount value={mandate.loss_budget} unit="USD" />,
                          },
                        ]}
                      />
                      <footer className={g.signature}>
                        <ShieldCheck size={14} aria-hidden="true" />
                        {m.mandates.signedBy} <span className="mono">{mandate.signed_by}</span>,{" "}
                        <Time at={mandate.signed_at} />
                      </footer>
                    </article>
                  ))}
                </div>
              </Panel>
            </div>
            <div className={s.span12}>
              <Panel title={m.mandates.drafts} origin={meta.data_origin} asOf={meta.as_of} flush>
                <p className={`${s.note} ${g.foot}`}>{m.mandates.draftHint}</p>
                {data.drafts.length === 0 ? (
                  <EmptyState title="Aucun brouillon en attente." />
                ) : (
                  data.drafts.map((draft) => (
                    <div key={draft.draft_id} className={s.section}>
                      <div className={g.draftHead}>
                        <FileSignature size={15} aria-hidden="true" />
                        <strong>{draft.title}</strong>
                        <span className="mono faint">{draft.draft_id}</span>
                        <Tag tone="warning">Non signé</Tag>
                      </div>
                      <p className={s.sub}>
                        Origine : {draft.origin} · créé le{" "}
                        {new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeZone: "UTC" }).format(
                          new Date(draft.created_at),
                        )}
                      </p>
                      <table className={s.metricTable}>
                        <caption className="visually-hidden">{draft.title}</caption>
                        <thead>
                          <tr>
                            <th scope="col">Champ</th>
                            <th scope="col">Actuel</th>
                            <th scope="col">Proposé</th>
                          </tr>
                        </thead>
                        <tbody>
                          {draft.changes.map((change) => (
                            <tr key={change.field}>
                              <th scope="row">{change.field}</th>
                              <td>{change.current}</td>
                              <td>
                                <strong>{change.proposed}</strong>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                      <PendingAction
                        label={m.mandates.sign}
                        milestone="4.7"
                        icon={<FileSignature size={14} aria-hidden="true" />}
                      />
                    </div>
                  ))
                )}
              </Panel>
            </div>
          </div>
        )}
      </Loaded>
    </>
  );
}

/* ---------------------------------------------------------------- Audit */

/** Checks that every event points to the hash of the previous one. Linkage only: hashes are recomputed server-side. */
export function chainLinked(events: AuditEvent[]): { ok: boolean; breakAt: number | null } {
  const ordered = [...events].sort((a, b) => a.seq - b.seq);
  for (let i = 1; i < ordered.length; i++) {
    const prev = ordered[i - 1];
    const cur = ordered[i];
    if (prev && cur && cur.prev_hash !== prev.hash) return { ok: false, breakAt: cur.seq };
  }
  return { ok: true, breakAt: null };
}

const AUDIT_CATEGORIES = [
  "ORDER",
  "RISK",
  "COMPLIANCE",
  "CONFIG",
  "SECURITY",
  "KILL_SWITCH",
  "DATA",
  "MODEL",
  "LAB",
  "CYCLE",
  "SYSTEM",
] as const;

export function AuditScreen() {
  const { m, locale } = useI18n();
  const query = useAudit();
  const [category, setCategory] = useState("");
  const [text, setText] = useState("");
  const columns = useMemo<Column<AuditEvent>[]>(
    () => [
      {
        id: "seq",
        header: m.audit.seq,
        cell: (e) => <span className="num">{e.seq}</span>,
        sortValue: (e) => e.seq,
        align: "end",
        width: "80px",
      },
      {
        id: "at",
        header: m.audit.occurredAt,
        cell: (e) => (
          <time className="num" dateTime={e.occurred_at}>
            {e.occurred_at.replace("T", " ").replace("Z", "")}
          </time>
        ),
        sortValue: (e) => e.occurred_at,
      },
      {
        id: "actor",
        header: m.audit.actor,
        cell: (e) => <span className="mono">{e.actor}</span>,
        sortValue: (e) => e.actor,
        priority: "low",
      },
      {
        id: "category",
        header: m.audit.category,
        cell: (e) => <Tag>{e.category}</Tag>,
        sortValue: (e) => e.category,
      },
      {
        id: "action",
        header: m.audit.action,
        cell: (e) => <span className="mono">{e.action}</span>,
        sortValue: (e) => e.action,
      },
      {
        id: "subject",
        header: m.audit.subject,
        cell: (e) => <span className="mono">{e.subject_id ?? "—"}</span>,
        priority: "low",
      },
      {
        id: "hash",
        header: "Empreinte",
        cell: (e) => <span className="mono faint">{e.hash?.slice(0, 12)}…</span>,
        priority: "low",
      },
    ],
    [m],
  );
  return (
    <>
      <PageHeader title={m.audit.title}>
        <label className={s.toolbar}>
          <span className={s.toolbarLabel}>{m.audit.category}</span>
          <select className={s.select} value={category} onChange={(e) => setCategory(e.target.value)}>
            <option value="">{m.common.all}</option>
            {AUDIT_CATEGORIES.map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </select>
        </label>
        <label className={s.toolbar}>
          <span className={s.toolbarLabel}>{m.common.search}</span>
          <input
            className={s.select}
            type="search"
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="action, objet, acteur"
          />
        </label>
      </PageHeader>
      <Loaded query={query} rows={14}>
        {(events, meta) => {
          const chain = chainLinked(events);
          const needle = text.trim().toLowerCase();
          const rows = events.filter(
            (e) =>
              (!category || e.category === category) &&
              (!needle || `${e.action} ${e.subject_id ?? ""} ${e.actor}`.toLowerCase().includes(needle)),
          );
          return (
            <Panel
              title={
                <>
                  {m.audit.title}{" "}
                  <span className={s.count}>
                    {m.audit.rows(formatAmount(String(rows.length), { digits: 0, locale }))}
                  </span>
                </>
              }
              origin={meta.data_origin}
              asOf={meta.as_of}
              flush
              actions={
                <span className={g.inline} data-ok={chain.ok}>
                  <Link2 size={14} aria-hidden="true" />
                  {chain.ok
                    ? `${m.audit.chain} : liens cohérents`
                    : `Rupture de chaîne au n° ${chain.breakAt}`}
                </span>
              }
            >
              <DataTable
                rows={rows}
                columns={columns}
                rowKey={(e) => e.event_id}
                caption={m.audit.title}
                initialSort={{ id: "seq", direction: "desc" }}
                maxHeight={620}
                empty={<EmptyState title={m.common.noResultFiltered} />}
              />
              <p className={`${s.note} ${g.foot}`}>
                L'interface vérifie seulement que chaque événement cite l'empreinte du précédent ; le recalcul
                des empreintes et la vérification de la base restent au serveur (
                <span className="mono">traderia audit verify</span>).
              </p>
            </Panel>
          );
        }}
      </Loaded>
    </>
  );
}

/* ---------------------------------------------------------------- System */

/** Mode opérationnel : les routes /services et /integrity de l'API locale ; maquette : les données fictives. */
export function SystemScreen() {
  const { info } = useDataSource();
  return info.mock ? <MockSystemScreen /> : <SystemHealth />;
}

function MockSystemScreen() {
  const { m } = useI18n();
  const services = useServices();
  const overview = useOverview();
  return (
    <>
      <PageHeader title={m.system.title} />
      <div className={s.grid}>
        <div className={s.span8}>
          <Loaded query={services} rows={8}>
            {(rows, meta) => (
              <Panel title={m.overview.services} origin={meta.data_origin} asOf={meta.as_of} flush>
                <table className={s.metricTable}>
                  <caption className="visually-hidden">{m.overview.services}</caption>
                  <thead>
                    <tr>
                      <th scope="col">Service</th>
                      <th scope="col">{m.common.status}</th>
                      <th scope="col">{m.system.heartbeat}</th>
                      <th scope="col" className={g.lowPriority}>
                        {m.system.version}
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((svc) => (
                      <tr key={svc.id}>
                        <th scope="row">
                          <span className={g.stacked}>
                            <span>{svc.name}</span>
                            <span className="faint">{svc.detail}</span>
                          </span>
                        </th>
                        <td>
                          <ServiceTag state={svc.state} />
                          {svc.milestone ? (
                            <span className={`${s.sub} ${g.milestone}`}>jalon {svc.milestone}</span>
                          ) : null}
                        </td>
                        <td>
                          <Time at={svc.since} seconds />
                        </td>
                        <td className={g.lowPriority}>
                          <span className="mono">{svc.version ?? "—"}</span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </Panel>
            )}
          </Loaded>
        </div>
        <div className={s.span4}>
          <Loaded query={overview} rows={4}>
            {(data, meta) => (
              <Panel title={m.system.checkpoints} origin={meta.data_origin} asOf={meta.as_of}>
                <KeyValues
                  items={[
                    {
                      label: "Vérification de la base",
                      value: (
                        <span className={g.inline} data-ok={data.integrity.verify_ok}>
                          {data.integrity.verify_ok ? "Conforme" : "Écart détecté"} ·{" "}
                          <Time at={data.integrity.last_verify_at} />
                        </span>
                      ),
                    },
                    {
                      label: "Point de contrôle hors site",
                      value: (
                        <span className={g.inline} data-ok={data.integrity.checkpoint_ok}>
                          {data.integrity.checkpoint_ok ? "À jour" : "En retard"} ·{" "}
                          <Time at={data.integrity.checkpoint_at} />
                        </span>
                      ),
                    },
                    { label: "Arrêt d'urgence", value: killSwitchText(data.kill_switch, m) },
                  ]}
                />
                <p className={s.note}>
                  Provenance de ces états : <OriginBadge origin={meta.data_origin} />
                </p>
              </Panel>
            )}
          </Loaded>
        </div>
      </div>
    </>
  );
}
