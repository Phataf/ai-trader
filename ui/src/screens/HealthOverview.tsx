/**
 * Operational overview (milestone 4.2, first vertical slice): services, integrity, protections and demo accounts
 * read from the local API. Rules (owner, 2026-12-08):
 * - a failed or missing read shows « indisponible », « non déployée » or « inconnue », never zero and never mock data;
 * - each block carries its source, its provenance and the instant of the read;
 * - green only for a demonstrated state (service running with a fresh heartbeat, chain verified);
 * - critical incidents, protections and freshness come first, on every screen width;
 * - no command: the emergency stop is shown as a state, without any active button.
 */
import type { UseQueryResult } from "@tanstack/react-query";
import { AlertOctagon, AlertTriangle, CheckCircle2, Info } from "lucide-react";
import type { ReactNode } from "react";
import { ApiError } from "@/api/client";
import type {
  AccountsResponse,
  AccountView,
  ChainView,
  EnvironmentResponse,
  IntegrityResponse,
  QueueView,
  ServicesResponse,
  ServiceView,
  Source,
} from "@/api/generated";
import { useApiAccounts, useApiEnvironment, useApiIntegrity, useApiServices } from "@/api/hooks";
import { AvailabilityTag, OriginBadge, Tag } from "@/components/Badges";
import type { Column } from "@/components/DataTable";
import { DataTable } from "@/components/DataTable";
import { Exact, Time } from "@/components/Figures";
import { EmptyState, KeyValues, PageHeader, Panel, Skeleton } from "@/components/Panel";
import { useI18n } from "@/i18n";
import type { Messages } from "@/i18n/fr";
import { formatUtc } from "@/lib/time";
import s from "./screens.module.css";

type Tone = "critical" | "warning" | "info";
interface Issue {
  key: string;
  tone: Tone;
  text: string;
}

const TONE_RANK: Record<Tone, number> = { critical: 0, warning: 1, info: 2 };
const TONE_ICON = { critical: AlertOctagon, warning: AlertTriangle, info: Info } as const;

export function formatAge(seconds: number | null, m: Messages): string {
  if (seconds === null) return "—";
  if (seconds < 120) return m.health.seconds(seconds);
  if (seconds < 7_200) return `${Math.floor(seconds / 60)} min`;
  if (seconds < 172_800) return `${Math.floor(seconds / 3_600)} h`;
  return `${Math.floor(seconds / 86_400)} j`;
}

function failureText(error: unknown, m: Messages): string {
  return error instanceof ApiError ? m.health.failure[error.failure] : m.health.failure.unreachable;
}

const serviceName = (id: string, m: Messages) => m.health.serviceNames[id] ?? id;
const tableName = (table: string) => `tia.${table}`;

/** Every anomaly visible in the data actually read, worst first. Absence of an issue proves only that. */
export function collectIssues(
  m: Messages,
  q: {
    environment: UseQueryResult<EnvironmentResponse>;
    services: UseQueryResult<ServicesResponse>;
    integrity: UseQueryResult<IntegrityResponse>;
    accounts: UseQueryResult<AccountsResponse>;
  },
): Issue[] {
  const out: Issue[] = [];
  const a = m.health.availability;
  const failed = (
    [
      ["environment", m.health.environment],
      ["services", m.health.services],
      ["integrity", m.health.integrity],
      ["accounts", m.health.accounts],
    ] as const
  ).filter(([k]) => q[k].isError);
  for (const [k, label] of failed) {
    out.push({
      key: `api-${k}`,
      tone: "critical",
      text: `${m.health.issue.api(label)} — ${failureText(q[k].error, m)}`,
    });
  }
  const metas = [
    q.environment.data?.meta,
    q.services.data?.meta,
    q.integrity.data?.meta,
    q.accounts.data?.meta,
  ];
  if (metas.some((meta) => meta && meta.database !== "AVAILABLE")) {
    out.push({ key: "database", tone: "critical", text: m.health.issue.database });
  }
  const env = q.environment.data?.environment;
  if (env && env.availability !== "AVAILABLE") {
    out.push({ key: "env", tone: "warning", text: `${m.health.issue.environment} (${a[env.availability]})` });
  }
  const integrity = q.integrity.isError ? undefined : q.integrity.data;
  if (integrity) {
    const ks = integrity.kill_switch;
    if (ks.availability === "AVAILABLE" && ks.level && ks.level !== "NONE") {
      const level = (m.overview.killSwitchLevel as Record<string, string>)[ks.level] ?? ks.level;
      out.push({ key: "ks", tone: "critical", text: m.health.issue.killSwitchActive(level) });
    } else if (ks.availability !== "AVAILABLE") {
      out.push({ key: "ks", tone: "warning", text: m.health.issue.killSwitch(a[ks.availability]) });
    }
    if (integrity.chains_availability !== "AVAILABLE") {
      out.push({
        key: "chains",
        tone: "warning",
        text: m.health.issue.chains(a[integrity.chains_availability]),
      });
    }
    for (const c of integrity.chains) {
      if (c.state === "BROKEN") {
        out.push({
          key: `c-${c.table}-${c.stream}`,
          tone: "critical",
          text: m.health.issue.chainBroken(tableName(c.table)),
        });
      } else if (c.state !== "VERIFIED") {
        out.push({
          key: `c-${c.table}-${c.stream}`,
          tone: "warning",
          text: m.health.issue.chainUnproven(tableName(c.table)),
        });
      }
    }
    const queues = integrity.queues;
    if (queues.availability !== "AVAILABLE") {
      out.push({ key: "queues", tone: "warning", text: m.health.issue.queues(a[queues.availability]) });
    }
    for (const queue of queues.queues) {
      if (queue.dead > 0)
        out.push({
          key: `d-${queue.queue}`,
          tone: "warning",
          text: m.health.issue.dead(queue.queue, queue.dead),
        });
      if (queue.lease_expired)
        out.push({ key: `l-${queue.queue}`, tone: "warning", text: m.health.issue.lease(queue.queue) });
    }
  }
  const services = q.services.isError ? undefined : q.services.data;
  for (const svc of services?.services ?? []) {
    if (svc.availability === "AVAILABLE" && svc.reported_status === "RUNNING") continue;
    const state =
      svc.availability === "AVAILABLE" && svc.reported_status
        ? m.health.reportedStatus[svc.reported_status]
        : a[svc.availability];
    const tone: Tone =
      svc.reported_status === "STOPPED" || svc.availability === "UNAVAILABLE" ? "critical" : "warning";
    out.push({
      key: `s-${svc.service}`,
      tone,
      text: m.health.issue.service(serviceName(svc.service, m), state),
    });
  }
  const accounts = q.accounts.isError ? undefined : q.accounts.data;
  if (accounts && accounts.declared_availability !== "AVAILABLE") {
    out.push({
      key: "declared",
      tone: "info",
      text: m.health.declaredUnavailable(a[accounts.declared_availability]),
    });
  }
  for (const acc of accounts?.accounts ?? []) {
    if (acc.snapshot.availability !== "AVAILABLE") {
      out.push({
        key: `a-${acc.account_ref}`,
        tone: "warning",
        text: m.health.issue.account(acc.account_ref, a[acc.snapshot.availability].toLowerCase()),
      });
    } else if (acc.snapshot.terminal_connected === false) {
      out.push({
        key: `t-${acc.account_ref}`,
        tone: "warning",
        text: m.health.issue.terminal(acc.account_ref),
      });
    }
  }
  return out.sort((x, y) => TONE_RANK[x.tone] - TONE_RANK[y.tone]);
}

function SourceLine({ source, readAt }: { source: Source; readAt?: string | null }) {
  const { m } = useI18n();
  return (
    <p className={s.note}>
      {m.health.source} : <span className="mono">{source.name}</span>
      {readAt ? (
        <>
          {" "}
          · {m.health.readAt} <Time at={readAt} seconds /> {m.common.utc}
        </>
      ) : null}
      {source.data_origin ? null : <> · {m.health.originNone}</>}
    </p>
  );
}

/** A block fed by one API read: failure replaces the whole content, never with an earlier value. */
function ApiPanel<T extends { meta: { generated_at: string } }>({
  title,
  query,
  origin,
  children,
  id,
}: {
  title: string;
  query: UseQueryResult<T>;
  origin?: Source["data_origin"];
  children: (data: T) => ReactNode;
  id: string;
}) {
  const { m } = useI18n();
  const asOf = query.isError ? undefined : query.data?.meta.generated_at;
  return (
    <Panel title={title} id={id} asOf={asOf} origin={origin ?? undefined}>
      {query.isPending ? (
        <Skeleton rows={3} />
      ) : query.isError ? (
        <div className={s.unavailable} role="alert">
          <AlertOctagon size={16} aria-hidden="true" />
          <span>
            <strong>{failureText(query.error, m)}.</strong> {m.health.failureDetail}
          </span>
        </div>
      ) : (
        children(query.data)
      )}
    </Panel>
  );
}

function ServiceState({ svc }: { svc: ServiceView }) {
  const { m } = useI18n();
  if (svc.availability !== "AVAILABLE" || svc.reported_status === null)
    return <AvailabilityTag availability={svc.availability} />;
  const running = svc.reported_status === "RUNNING";
  const Icon = running ? CheckCircle2 : svc.reported_status === "STOPPED" ? AlertOctagon : AlertTriangle;
  const tone = running ? "ok" : svc.reported_status === "STOPPED" ? "critical" : "warning";
  return (
    <span className={s.healthStatus} data-tone={tone}>
      <Icon size={14} strokeWidth={2} aria-hidden="true" />
      {m.health.reportedStatus[svc.reported_status]}
    </span>
  );
}

function ChainState({ chain }: { chain: ChainView }) {
  const { m } = useI18n();
  if (chain.availability !== "AVAILABLE" || chain.state === null)
    return <AvailabilityTag availability={chain.availability} />;
  const tone = chain.state === "VERIFIED" ? "ok" : chain.state === "BROKEN" ? "critical" : "warning";
  const Icon =
    chain.state === "VERIFIED" ? CheckCircle2 : chain.state === "BROKEN" ? AlertOctagon : AlertTriangle;
  return (
    <span className={s.healthStatus} data-tone={tone}>
      <Icon size={14} strokeWidth={2} aria-hidden="true" />
      {m.health.chainStates[chain.state]}
    </span>
  );
}

function Priorities({ issues, readAt }: { issues: Issue[]; readAt: string | null }) {
  const { m, locale } = useI18n();
  return (
    <section className={`${s.span12} ${s.healthPriorities}`} aria-labelledby="health-priorities">
      <h2 className={s.sectionTitle} id="health-priorities">
        {m.health.priorities}
      </h2>
      {issues.length === 0 ? (
        <p className={s.listText}>
          {readAt ? m.health.noGap(`${formatUtc(readAt, locale, { seconds: true, date: false })} UTC`) : "—"}
        </p>
      ) : (
        <ul className={s.list}>
          {issues.map((issue) => {
            const Icon = TONE_ICON[issue.tone];
            return (
              <li key={issue.key} className={s.listItem}>
                <span className={s.healthStatus} data-tone={issue.tone}>
                  <Icon size={14} strokeWidth={2} aria-hidden="true" />
                  <span className="visually-hidden">
                    {issue.tone === "critical"
                      ? m.severity.CRITICAL
                      : issue.tone === "warning"
                        ? m.severity.WARNING
                        : m.severity.INFO}{" "}
                    :{" "}
                  </span>
                </span>
                <span className={s.listMain}>
                  <span className={s.listTitle}>{issue.text}</span>
                </span>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

function useServiceColumns(m: Messages): Column<ServiceView>[] {
  return [
    {
      id: "service",
      header: m.health.service,
      cell: (r) => <span className={s.listTitle}>{serviceName(r.service, m)}</span>,
      sortValue: (r) => r.service,
    },
    { id: "state", header: m.health.reported, cell: (r) => <ServiceState svc={r} /> },
    {
      id: "heartbeat",
      header: m.health.heartbeat,
      cell: (r) =>
        r.heartbeat_at ? (
          <Time at={r.heartbeat_at} seconds />
        ) : (
          <span className="faint">{m.health.notReported}</span>
        ),
      sortValue: (r) => r.heartbeat_at,
    },
    {
      id: "age",
      header: m.health.age,
      cell: (r) => <span className="num">{formatAge(r.heartbeat_age_seconds, m)}</span>,
      sortValue: (r) => r.heartbeat_age_seconds,
      align: "end",
    },
    {
      id: "freshness",
      header: m.health.freshness,
      cell: (r) => <AvailabilityTag availability={r.availability} />,
      priority: "low",
    },
    {
      id: "version",
      header: m.health.version,
      cell: (r) => <span className="num">{r.version ?? "—"}</span>,
      align: "end",
      priority: "low",
    },
  ];
}

function useChainColumns(m: Messages): Column<ChainView>[] {
  return [
    {
      id: "table",
      header: m.health.chain,
      cell: (r) => <span className="mono">{tableName(r.table)}</span>,
      sortValue: (r) => r.table,
    },
    { id: "state", header: m.health.chainState, cell: (r) => <ChainState chain={r} /> },
    {
      id: "records",
      header: m.health.records,
      cell: (r) => <span className="num">{r.records ?? "—"}</span>,
      align: "end",
    },
    {
      id: "head",
      header: m.health.head,
      cell: (r) => (r.head_recorded_at ? <Time at={r.head_recorded_at} /> : "—"),
      priority: "low",
    },
    {
      id: "stream",
      header: m.health.stream,
      cell: (r) => <span className="mono">{r.stream}</span>,
      priority: "low",
    },
  ];
}

function useQueueColumns(m: Messages): Column<QueueView>[] {
  return [
    {
      id: "queue",
      header: m.health.queue,
      cell: (r) => <span className="mono">{r.queue}</span>,
      sortValue: (r) => r.queue,
    },
    {
      id: "ready",
      header: m.health.ready,
      cell: (r) => <span className="num">{r.ready}</span>,
      align: "end",
      sortValue: (r) => r.ready,
    },
    {
      id: "claimed",
      header: m.health.claimed,
      cell: (r) => <span className="num">{r.claimed}</span>,
      align: "end",
    },
    {
      id: "dead",
      header: m.health.dead,
      cell: (r) => (r.dead > 0 ? <Tag tone="warning">{r.dead}</Tag> : <span className="num">0</span>),
      align: "end",
      sortValue: (r) => r.dead,
    },
    {
      id: "lease",
      header: m.health.lease,
      cell: (r) =>
        r.lease_expired ? (
          <Tag tone="warning">{m.health.leaseExpired}</Tag>
        ) : (
          <span className="faint">{m.health.leaseOk}</span>
        ),
    },
    {
      id: "oldest",
      header: m.health.oldestReady,
      cell: (r) => (r.oldest_ready_at ? <Time at={r.oldest_ready_at} seconds /> : "—"),
      priority: "low",
    },
  ];
}

function Money({ value, currency }: { value: string | null; currency: string | null }) {
  return (
    <>
      <Exact value={value} /> {value !== null && currency ? <span className="unit">{currency}</span> : null}
    </>
  );
}

function AccountCard({ account }: { account: AccountView }) {
  const { m } = useI18n();
  const snap = account.snapshot;
  const shown = snap.availability === "AVAILABLE" || snap.availability === "STALE";
  const bool = (v: boolean | null, yes: string, no: string) => (v === null ? "—" : v ? yes : no);
  return (
    <article className={s.healthAccount} aria-labelledby={`acc-${account.account_ref}`}>
      <header className={s.healthAccountHead}>
        <h3 className={s.listTitle} id={`acc-${account.account_ref}`}>
          <span className="mono">{account.account_ref}</span>
        </h3>
        {snap.source.data_origin ? <OriginBadge origin={snap.source.data_origin} /> : null}
        <AvailabilityTag availability={snap.availability} />
      </header>
      <KeyValues
        items={[
          {
            label: m.health.accountType,
            value: account.declared ? (
              <>
                <span className="mono">{account.declared.account_type}</span>{" "}
                <span className="faint">({m.health.declaredByOwner})</span>
              </>
            ) : (
              <span className="faint">{m.health.notDeclared}</span>
            ),
          },
          ...(account.declared
            ? [{ label: m.health.approach, value: <span className="mono">{account.declared.approach}</span> }]
            : []),
          {
            label: m.health.captured,
            value: snap.captured_at ? (
              <>
                <Time at={snap.captured_at} seconds /> · {m.health.ago(formatAge(snap.age_seconds, m))}
              </>
            ) : (
              "—"
            ),
          },
          ...(shown
            ? [
                { label: m.health.balance, value: <Money value={snap.balance} currency={snap.currency} /> },
                { label: m.health.equity, value: <Money value={snap.equity} currency={snap.currency} /> },
                { label: m.health.margin, value: <Money value={snap.margin} currency={snap.currency} /> },
                {
                  label: m.health.freeMargin,
                  value: <Money value={snap.free_margin} currency={snap.currency} />,
                },
                {
                  label: m.health.terminal,
                  value: bool(snap.terminal_connected, m.health.connected, m.health.disconnected),
                },
                { label: m.health.tradeAllowed, value: bool(snap.trade_allowed, m.health.yes, m.health.no) },
                {
                  label: m.health.positions,
                  value: <span className="num">{snap.open_positions ?? "—"}</span>,
                },
              ]
            : []),
          {
            label: m.health.clock,
            value:
              account.server_clock.availability === "AVAILABLE" &&
              account.server_clock.offset_seconds !== null ? (
                <span className="num">{m.health.seconds(account.server_clock.offset_seconds)}</span>
              ) : (
                <AvailabilityTag availability={account.server_clock.availability} />
              ),
          },
        ]}
      />
      <SourceLine source={snap.source} />
    </article>
  );
}

function latestRead(queries: UseQueryResult<{ meta: { generated_at: string } }>[]): string | null {
  const instants = queries.flatMap((q) => (q.isError || !q.data ? [] : [q.data.meta.generated_at])).sort();
  return instants.at(-1) ?? null;
}

export function HealthOverview() {
  const { m } = useI18n();
  const environment = useApiEnvironment();
  const services = useApiServices();
  const integrity = useApiIntegrity();
  const accounts = useApiAccounts();
  const serviceColumns = useServiceColumns(m);
  const chainColumns = useChainColumns(m);
  const queueColumns = useQueueColumns(m);
  const pending = [environment, services, integrity, accounts].every((q) => q.isPending);
  const issues = collectIssues(m, { environment, services, integrity, accounts });
  const readAt = latestRead([environment, services, integrity, accounts]);

  return (
    <>
      <PageHeader title={m.health.title} />
      <p className={s.note}>{m.health.sourceNote}</p>
      {pending ? (
        <Skeleton rows={8} />
      ) : (
        <div className={s.grid}>
          <Priorities issues={issues} readAt={readAt} />

          <div className={`${s.span4} ${s.stack}`}>
            <ApiPanel title={m.health.protections} query={integrity} id="health-protections">
              {(data) => {
                const ks = data.kill_switch;
                const level =
                  ks.level === null
                    ? null
                    : ((m.overview.killSwitchLevel as Record<string, string>)[ks.level] ?? ks.level);
                return (
                  <>
                    <KeyValues
                      items={[
                        {
                          label: m.health.killSwitch,
                          value:
                            ks.availability === "AVAILABLE" && level ? (
                              <strong>{level}</strong>
                            ) : (
                              <AvailabilityTag availability={ks.availability} />
                            ),
                        },
                        { label: m.health.since, value: ks.since ? <Time at={ks.since} seconds /> : "—" },
                        {
                          label: m.health.recordedAt,
                          value: ks.recorded_at ? <Time at={ks.recorded_at} seconds /> : "—",
                        },
                      ]}
                    />
                    <p className={s.note}>{m.health.noCommand}</p>
                    <SourceLine source={ks.source} readAt={data.meta.generated_at} />
                  </>
                );
              }}
            </ApiPanel>
            <ApiPanel title={m.health.environment} query={environment} id="health-environment">
              {(data) => {
                const env = data.environment;
                return (
                  <>
                    <KeyValues
                      items={[
                        {
                          label: m.health.environment,
                          value: env.kind ? (
                            m.health.environmentKind[env.kind]
                          ) : (
                            <AvailabilityTag availability={env.availability} />
                          ),
                        },
                        {
                          label: m.health.declaredAt,
                          value: env.declared_at ? <Time at={env.declared_at} /> : "—",
                        },
                        {
                          label: m.health.expectedOrigin,
                          value: env.expected_data_origin ? (
                            <OriginBadge origin={env.expected_data_origin} />
                          ) : (
                            "—"
                          ),
                        },
                      ]}
                    />
                    <SourceLine source={env.source} readAt={data.meta.generated_at} />
                  </>
                );
              }}
            </ApiPanel>
          </div>

          <div className={`${s.span8} ${s.stack}`}>
            <ApiPanel title={m.health.services} query={services} id="health-services">
              {(data) => (
                <>
                  <DataTable
                    rows={[...data.services]}
                    columns={serviceColumns}
                    rowKey={(r) => r.service}
                    caption={m.health.servicesList}
                  />
                  <p className={s.note}>
                    {m.health.staleAfter(data.stale_after_seconds)} {m.health.source} :{" "}
                    <span className="mono">tia.service_states</span>
                    {" · "}
                    {m.health.originNone}
                  </p>
                </>
              )}
            </ApiPanel>
            <ApiPanel title={m.health.integrity} query={integrity} id="health-integrity">
              {(data) => (
                <>
                  {data.chains_availability !== "AVAILABLE" ? (
                    <p className={s.listText}>
                      <AvailabilityTag availability={data.chains_availability} />
                    </p>
                  ) : (
                    <DataTable
                      rows={[...data.chains]}
                      columns={chainColumns}
                      rowKey={(r) => `${r.table}/${r.stream}`}
                      caption={m.health.chainsList}
                      empty={<EmptyState title={m.health.noChain} />}
                    />
                  )}
                </>
              )}
            </ApiPanel>
            <ApiPanel title={m.health.queues} query={integrity} id="health-queues">
              {(data) => {
                const queues = data.queues;
                return (
                  <>
                    {queues.availability !== "AVAILABLE" ? (
                      <p className={s.listText}>
                        <AvailabilityTag availability={queues.availability} />
                      </p>
                    ) : (
                      <DataTable
                        rows={[...queues.queues]}
                        columns={queueColumns}
                        rowKey={(r) => r.queue}
                        caption={m.health.queuesList}
                      />
                    )}
                    <p className={s.note}>
                      {m.health.queuesNote}{" "}
                      {queues.availability === "AVAILABLE" ? m.health.queuesZeroNote : null}
                    </p>
                    <SourceLine source={queues.source} readAt={queues.read_at} />
                  </>
                );
              }}
            </ApiPanel>
          </div>

          <div className={s.span12}>
            <ApiPanel title={m.health.accounts} query={accounts} id="health-accounts">
              {(data) =>
                data.accounts.length === 0 ? (
                  <EmptyState title={m.health.noAccount}>
                    {data.declared_availability !== "AVAILABLE"
                      ? m.health.declaredUnavailable(m.health.availability[data.declared_availability])
                      : null}
                  </EmptyState>
                ) : (
                  <>
                    <div className={s.healthAccounts}>
                      {data.accounts.map((account) => (
                        <AccountCard key={account.account_ref} account={account} />
                      ))}
                    </div>
                    <p className={s.note}>{m.health.staleAfter(data.stale_after_seconds)}</p>
                  </>
                )
              }
            </ApiPanel>
          </div>
        </div>
      )}
    </>
  );
}
