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
import { AlertOctagon, AlertTriangle, CheckCircle2, ChevronDown, Info } from "lucide-react";
import type { ReactNode } from "react";
import { useState } from "react";
import { ApiError } from "@/api/client";
import type {
  AccountsResponse,
  AccountView,
  ChainView,
  EnvironmentResponse,
  IntegrityResponse,
  ObservationPassView,
  ObservationResponse,
  ObservationSeriesView,
  QueueView,
  ServicesResponse,
  ServiceView,
  Source,
} from "@/api/generated";
import {
  useApiAccounts,
  useApiEnvironment,
  useApiIntegrity,
  useApiObservation,
  useApiServices,
} from "@/api/hooks";
import { AvailabilityTag, OriginBadge, Tag } from "@/components/Badges";
import type { Column } from "@/components/DataTable";
import { DataTable } from "@/components/DataTable";
import { Exact, Time } from "@/components/Figures";
import { EmptyState, KeyValues, PageHeader, Panel, Skeleton } from "@/components/Panel";
import { useI18n } from "@/i18n";
import type { Messages } from "@/i18n/fr";
import { useClockQualified } from "@/lib/clock";
import { formatUtc } from "@/lib/time";
import { useMediaQuery } from "@/lib/useMediaQuery";
import s from "./screens.module.css";
import { SimulationStopNote, stopNotRead } from "./simulationStop";
import { levelName, StopDoubtNote, StopLevel, shownLevel, stopBeatItems } from "./stopReading";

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
    environment?: UseQueryResult<EnvironmentResponse>;
    services: UseQueryResult<ServicesResponse>;
    integrity: UseQueryResult<IntegrityResponse>;
    accounts?: UseQueryResult<AccountsResponse>;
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
  ).filter(([k]) => q[k]?.isError);
  if (failed.length === 4) {
    // One banner instead of four identical lines; each section still shows its own unavailable state.
    return [
      { key: "api-all", tone: "critical", text: m.health.allFailed(failureText(q.environment?.error, m)) },
    ];
  }
  for (const [k, label] of failed) {
    out.push({
      key: `api-${k}`,
      tone: "critical",
      text: `${m.health.issue.api(label)} — ${failureText(q[k]?.error, m)}`,
    });
  }
  const metas = [
    q.environment?.data?.meta,
    q.services.data?.meta,
    q.integrity.data?.meta,
    q.accounts?.data?.meta,
  ];
  if (metas.some((meta) => meta && meta.database !== "AVAILABLE")) {
    out.push({ key: "database", tone: "critical", text: m.health.issue.database });
  }
  const env = q.environment?.data?.environment;
  if (env && env.availability !== "AVAILABLE") {
    out.push({ key: "env", tone: "warning", text: `${m.health.issue.environment} (${a[env.availability]})` });
  }
  const integrity = q.integrity.isError ? undefined : q.integrity.data;
  if (integrity) {
    const ks = integrity.kill_switch;
    const level = shownLevel(ks);
    if (level !== null && level !== "NONE") {
      const old = ks.availability === "STALE" ? m.health.issue.killSwitchOld : "";
      const text = `${m.health.issue.killSwitchActive(levelName(level, m))}${old}`;
      out.push({ key: "ks", tone: "critical", text });
    } else if (stopNotRead(integrity.meta, ks)) {
      out.push({ key: "ks", tone: "warning", text: m.health.simulationStop.issue });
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
        const unproven = c.state === "WITHHELD" ? m.health.issue.chainWithheld : m.health.issue.chainUnproven;
        out.push({
          key: `c-${c.table}-${c.stream}`,
          tone: "warning",
          text: unproven(tableName(c.table)),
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
  const notDeployed = (services?.services ?? []).filter((svc) => svc.availability === "NOT_DEPLOYED");
  if (notDeployed.length > 0) {
    out.push({
      key: "s-not-deployed",
      tone: "warning",
      text: m.health.issue.notDeployed(notDeployed.map((svc) => serviceName(svc.service, m)).join(", ")),
    });
  }
  for (const svc of services?.services ?? []) {
    if (svc.availability === "NOT_DEPLOYED") continue;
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
  const accounts = q.accounts?.isError ? undefined : q.accounts?.data;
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

export function SourceLine({ source, readAt }: { source: Source; readAt?: string | null }) {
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

/** How a long block folds on a phone: a one-line state that stays visible, open by default when it needs a look. */
interface Fold<T> {
  summary: (data: T) => string;
  attention: (data: T) => boolean;
}

/**
 * A block fed by one API read: failure replaces the whole content, never with an earlier value. `quiet` drops the
 * repeated explanation when the page-level banner already gives it; the section keeps its own unavailable state.
 */
export function ApiPanel<T extends { meta: { generated_at: string } }>({
  title,
  query,
  origin,
  children,
  id,
  fold,
  compact = false,
  quiet = false,
}: {
  title: string;
  query: UseQueryResult<T>;
  origin?: Source["data_origin"];
  children: (data: T) => ReactNode;
  id: string;
  fold?: Fold<T>;
  compact?: boolean;
  quiet?: boolean;
}) {
  const { m } = useI18n();
  const [choice, setChoice] = useState<boolean | null>(null);
  const asOf = query.isError ? undefined : query.data?.meta.generated_at;
  const read = query.isSuccess ? query.data : undefined;
  // A failed read has nothing to unfold: its state is the whole block.
  const foldable = compact && fold !== undefined && read !== undefined;
  const open = !foldable || (choice ?? fold.attention(read));
  const bodyId = `${id}-body`;
  const failure = query.isError ? failureText(query.error, m) : "";
  const heading = foldable ? (
    <button
      type="button"
      className={s.foldToggle}
      aria-expanded={open}
      aria-controls={bodyId}
      onClick={() => setChoice(!open)}
    >
      <ChevronDown size={16} strokeWidth={2} aria-hidden="true" className={s.foldIcon} />
      <span>{title}</span>
    </button>
  ) : (
    title
  );
  let body: ReactNode;
  if (query.isPending) body = <Skeleton rows={3} />;
  else if (!open) body = <p className={s.foldSummary}>{read && fold ? fold.summary(read) : null}</p>;
  else if (query.isError)
    body = (
      <div className={s.unavailable} role={quiet ? undefined : "alert"}>
        <AlertOctagon size={16} aria-hidden="true" />
        <span>
          <strong>{failure}.</strong> {quiet ? null : m.health.failureDetail}
        </span>
      </div>
    );
  else body = read ? children(read) : null;
  return (
    <Panel title={heading} id={id} asOf={asOf} origin={origin ?? undefined}>
      <div id={bodyId}>{body}</div>
    </Panel>
  );
}

const SERVICES_FOLD: (m: Messages) => Fold<ServicesResponse> = (m) => ({
  summary: ({ services }) => {
    const running = services.filter((v) => v.availability === "AVAILABLE" && v.reported_status === "RUNNING");
    const absent = services.filter((v) => v.availability === "NOT_DEPLOYED").length;
    const head = m.health.summary.services(running.length, services.length);
    return absent > 0 ? `${head} · ${m.health.summary.notDeployed(absent)}` : head;
  },
  // A service not deployed is listed in the priorities and in the summary; it alone does not unfold the block.
  attention: ({ services }) =>
    services.some(
      (v) =>
        v.availability !== "NOT_DEPLOYED" &&
        !(v.availability === "AVAILABLE" && v.reported_status === "RUNNING"),
    ),
});

const CHAINS_FOLD: (m: Messages) => Fold<IntegrityResponse> = (m) => ({
  summary: (d) =>
    d.chains_availability !== "AVAILABLE"
      ? m.health.availability[d.chains_availability]
      : m.health.summary.chains(d.chains.filter((c) => c.state === "VERIFIED").length, d.chains.length),
  attention: (d) => d.chains_availability !== "AVAILABLE" || d.chains.some((c) => c.state !== "VERIFIED"),
});

const QUEUES_FOLD: (m: Messages) => Fold<IntegrityResponse> = (m) => ({
  summary: ({ queues }) =>
    queues.availability !== "AVAILABLE"
      ? m.health.availability[queues.availability]
      : m.health.summary.queues(
          queues.queues.reduce((n, q) => n + q.ready, 0),
          queues.queues.reduce((n, q) => n + q.dead, 0),
        ),
  attention: ({ queues }) =>
    queues.availability !== "AVAILABLE" || queues.queues.some((q) => q.dead > 0 || q.lease_expired),
});

/** The list holds the demo accounts only: over a simulation database, empty does not mean that no account exists. */
function noAccountText(m: Messages, meta: AccountsResponse["meta"]): string {
  return meta.environment === "SIMULATION" ? m.health.simulatedNotShown : m.health.noAccount;
}

const ACCOUNTS_FOLD: (m: Messages, qualified: boolean) => Fold<AccountsResponse> = (m, qualified) => ({
  summary: ({ accounts, meta }) =>
    accounts.length === 0
      ? noAccountText(m, meta)
      : (qualified ? m.health.summary.accounts : m.health.summary.accountsUnqualified)(
          accounts.filter((a) => a.snapshot.availability === "AVAILABLE").length,
          accounts.length,
        ),
  attention: (d) =>
    d.declared_availability !== "AVAILABLE" ||
    d.accounts.some(
      (a) => a.snapshot.availability !== "AVAILABLE" || a.snapshot.terminal_connected === false,
    ),
});

function ServiceState({ svc }: { svc: ServiceView }) {
  const { m } = useI18n();
  const qualified = useClockQualified();
  if (svc.availability !== "AVAILABLE" || svc.reported_status === null)
    return <AvailabilityTag availability={svc.availability} />;
  const running = svc.reported_status === "RUNNING";
  const Icon = running ? CheckCircle2 : svc.reported_status === "STOPPED" ? AlertOctagon : AlertTriangle;
  // Un battement « frais » se juge sur l'horloge : sans qualification (D3), un service en marche n'est pas vert.
  const tone = running
    ? qualified
      ? "ok"
      : "info"
    : svc.reported_status === "STOPPED"
      ? "critical"
      : "warning";
  return (
    <span className={s.healthStatus} data-tone={tone}>
      <Icon size={14} strokeWidth={2} aria-hidden="true" />
      {m.health.reportedStatus[svc.reported_status]}
    </span>
  );
}

function ChainState({ chain }: { chain: ChainView }) {
  const { m } = useI18n();
  // L'API rend « inconnue » toute chaîne non vérifiée : l'état précis (rompue, retenue) prime sur cette étiquette.
  if (chain.state === null) return <AvailabilityTag availability={chain.availability} />;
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

function Priorities({ issues, readAt, down }: { issues: Issue[]; readAt: string | null; down: boolean }) {
  const { m, locale } = useI18n();
  return (
    <section
      className={`${s.span12} ${s.healthPriorities}`}
      data-down={down || undefined}
      aria-labelledby="health-priorities"
    >
      <h2 className={s.sectionTitle} id="health-priorities">
        {m.health.priorities}
      </h2>
      {issues.length === 0 ? (
        <p className={s.listText}>
          {readAt ? m.health.noGap(`${formatUtc(readAt, locale, { seconds: true, date: false })} UTC`) : "—"}
        </p>
      ) : (
        <div role={down ? "alert" : undefined}>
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
        </div>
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
      {snap.availability === "NOT_DEPLOYED" ? (
        <>
          <p className={s.note}>{m.health.noSnapshot}</p>
          <p className={s.note}>{m.health.noXmSnapshot}</p>
        </>
      ) : null}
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

type Shared = { compact: boolean; quiet: boolean };

function ProtectionsPanel({ query, quiet }: { query: UseQueryResult<IntegrityResponse>; quiet: boolean }) {
  const { m } = useI18n();
  return (
    <ApiPanel title={m.health.protections} query={query} id="health-protections" quiet={quiet}>
      {(data) => {
        const ks = data.kill_switch;
        const level = shownLevel(ks);
        const unread = stopNotRead(data.meta, ks);
        return (
          <>
            <KeyValues
              items={[
                {
                  label: m.health.killSwitch,
                  value: unread ? (
                    <strong>{m.health.simulationStop.value}</strong>
                  ) : level !== null ? (
                    <StopLevel stop={ks} level={level} />
                  ) : (
                    <AvailabilityTag availability={ks.availability} />
                  ),
                },
                {
                  label: m.health.since,
                  value: !unread && ks.since ? <Time at={ks.since} seconds /> : "—",
                },
                {
                  label: m.health.recordedAt,
                  value: !unread && ks.recorded_at ? <Time at={ks.recorded_at} seconds /> : "—",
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
  );
}

function ServicesPanel({ query, shared }: { query: UseQueryResult<ServicesResponse>; shared: Shared }) {
  const { m } = useI18n();
  const columns = useServiceColumns(m);
  return (
    <ApiPanel
      title={m.health.services}
      query={query}
      id="health-services"
      fold={SERVICES_FOLD(m)}
      {...shared}
    >
      {(data) => (
        <>
          <DataTable
            rows={[...data.services]}
            columns={columns}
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
  );
}

function IntegrityPanel({ query, shared }: { query: UseQueryResult<IntegrityResponse>; shared: Shared }) {
  const { m } = useI18n();
  const columns = useChainColumns(m);
  return (
    <ApiPanel
      title={m.health.integrity}
      query={query}
      id="health-integrity"
      fold={CHAINS_FOLD(m)}
      {...shared}
    >
      {(data) => (
        <>
          {data.chains_availability !== "AVAILABLE" ? (
            <p className={s.listText}>
              <AvailabilityTag availability={data.chains_availability} />
            </p>
          ) : (
            <DataTable
              rows={[...data.chains]}
              columns={columns}
              rowKey={(r) => `${r.table}/${r.stream}`}
              caption={m.health.chainsList}
              empty={<EmptyState title={m.health.noChain} />}
            />
          )}
        </>
      )}
    </ApiPanel>
  );
}

function QueuesPanel({ query, shared }: { query: UseQueryResult<IntegrityResponse>; shared: Shared }) {
  const { m } = useI18n();
  const columns = useQueueColumns(m);
  return (
    <ApiPanel title={m.health.queues} query={query} id="health-queues" fold={QUEUES_FOLD(m)} {...shared}>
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
                columns={columns}
                rowKey={(r) => r.queue}
                caption={m.health.queuesList}
              />
            )}
            <p className={s.note}>
              {m.health.queuesNote} {queues.availability === "AVAILABLE" ? m.health.queuesZeroNote : null}
            </p>
            <SourceLine source={queues.source} readAt={queues.read_at} />
          </>
        );
      }}
    </ApiPanel>
  );
}

export function HealthOverview() {
  const { m } = useI18n();
  const qualified = useClockQualified();
  const environment = useApiEnvironment();
  const services = useApiServices();
  const integrity = useApiIntegrity();
  const accounts = useApiAccounts();
  const pending = [environment, services, integrity, accounts].every((q) => q.isPending);
  const issues = collectIssues(m, { environment, services, integrity, accounts });
  const readAt = latestRead([environment, services, integrity, accounts]);
  const down = [environment, services, integrity, accounts].every((q) => q.isError);
  const compact = useMediaQuery("(max-width: 767px)");
  const shared = { compact, quiet: down };

  return (
    <>
      <PageHeader title={m.health.title} />
      <p className={s.note}>{m.health.sourceNote}</p>
      {pending ? (
        <Skeleton rows={8} />
      ) : (
        <div className={s.grid}>
          <Priorities issues={issues} readAt={readAt} down={down} />

          <div className={`${s.span4} ${s.stack}`}>
            <ProtectionsPanel query={integrity} quiet={down} />
            <ApiPanel title={m.health.environment} query={environment} id="health-environment" quiet={down}>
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
            <ServicesPanel query={services} shared={shared} />
            <IntegrityPanel query={integrity} shared={shared} />
            <QueuesPanel query={integrity} shared={shared} />
          </div>

          <div className={s.span12}>
            <ApiPanel
              title={m.health.accounts}
              query={accounts}
              id="health-accounts"
              fold={ACCOUNTS_FOLD(m, qualified)}
              {...shared}
            >
              {(data) =>
                data.accounts.length === 0 ? (
                  <EmptyState title={noAccountText(m, data.meta)}>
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

/**
 * Rapport d'observation du compte de démo A (D11, RACCORD-A du propriétaire, 2026-12-20) : une observation
 * historique, jamais une connexion active. Les niveaux ne s'affichent que si le rapport est prouvé par son issue
 * (« terminé », code de sortie cohérent, empreintes attendues conformes ou non fournies) ; sinon « preuve absente » ou
 * « rapport refusé », sans niveau. La lecture du solde validée est distincte du montant, jamais lu ni affiché.
 */
function ObservationPanel({ query, shared }: { query: UseQueryResult<ObservationResponse>; shared: Shared }) {
  const { m } = useI18n();
  const o = m.observation;
  const yesNo = (value: boolean) => (value ? o.yes : o.no);
  return (
    <ApiPanel
      title={o.title}
      query={query}
      id="health-observation"
      origin={
        query.data?.read || query.data?.series?.latest_proven ? query.data.source.data_origin : undefined
      }
      quiet={shared.quiet}
    >
      {(data) => {
        const files = (
          <KeyValues
            items={[
              {
                label: `${o.reportFile} · ${o.sha256}`,
                value: (
                  <span className={s.stackedMono}>
                    <span>{data.report_file ?? o.unnamed}</span>
                    <span className="mono">{data.report_sha256 ?? "—"}</span>
                  </span>
                ),
              },
              {
                label: `${o.issueFile} · ${o.sha256}`,
                value: (
                  <span className={s.stackedMono}>
                    <span>{data.issue_file ?? o.unnamed}</span>
                    <span className="mono">{data.issue_sha256 ?? "—"}</span>
                  </span>
                ),
              },
              { label: o.checksums, value: o.checksumState[data.checksums] },
            ]}
          />
        );
        const reasons =
          data.refusals.length > 0 ? (
            <p className={s.listText}>
              {o.reasons} : {data.refusals.map((r) => o.refusals[r]).join(" ; ")}
            </p>
          ) : null;
        let body: ReactNode;
        if (data.availability === "AVAILABLE" && data.series) {
          body = <ObservationSeriesBody series={data.series} />;
        } else if (data.availability === "NOT_DEPLOYED") {
          body = <EmptyState title={o.notDeployed}>{o.notDeployedDetail}</EmptyState>;
        } else if (data.availability !== "AVAILABLE" || data.proof === null) {
          body = (
            <>
              <div className={s.unavailable}>
                <AlertOctagon size={16} aria-hidden="true" />
                <span>
                  <strong>{o.unavailable}.</strong>
                </span>
              </div>
              {reasons}
            </>
          );
        } else if (data.proof === "ABSENT") {
          body = (
            <>
              <div className={s.unavailable}>
                <AlertTriangle size={16} aria-hidden="true" />
                <span>
                  <strong>{o.proofAbsent}.</strong> {o.proofAbsentDetail}
                </span>
              </div>
              {files}
            </>
          );
        } else if (data.proof === "REFUSED" || data.read === null) {
          body = (
            <>
              <div className={s.unavailable} role="alert">
                <AlertOctagon size={16} aria-hidden="true" />
                <span>
                  <strong>{o.refused}.</strong> {o.refusedDetail}
                </span>
              </div>
              {reasons}
              {files}
            </>
          );
        } else {
          const read = data.read;
          const issue = data.issue;
          const result =
            read.result === "OBSERVED"
              ? o.observed
              : `${o.launcherRefusal}${read.launcher_tier ? ` (${o.tier} ${read.launcher_tier})` : ""}${
                  read.launcher_reasons.length > 0 ? ` : ${read.launcher_reasons.join(", ")}` : ""
                }`;
          body = (
            <>
              <KeyValues
                items={[
                  {
                    label: o.provenance,
                    value: (
                      <span className={s.inline}>
                        {data.source.data_origin ? <OriginBadge origin={data.source.data_origin} /> : "—"}
                        {read.account ? <span>{read.account}</span> : null}
                      </span>
                    ),
                  },
                  { label: o.result, value: result },
                  {
                    label: o.level,
                    value: <strong>{read.complete ? o.complete : o.partial(o.levels[read.level])}</strong>,
                  },
                  { label: o.attached, value: yesNo(read.attached) },
                  { label: o.accountChecked, value: yesNo(read.account_checked) },
                  { label: o.balanceRead, value: yesNo(read.balance_read) },
                  { label: o.amount, value: o.amountNotAvailable },
                  {
                    label: o.proof,
                    value: issue ? o.outcome(issue.outcome, issue.exit_code) : "—",
                  },
                  {
                    label: o.startedAt,
                    value: issue?.started_at ? (
                      <>
                        <Time at={issue.started_at} seconds /> {m.common.utc}
                      </>
                    ) : (
                      "—"
                    ),
                  },
                  {
                    label: o.endedAt,
                    value: (
                      <>
                        <Time at={read.observed_at} seconds /> {m.common.utc}
                      </>
                    ),
                  },
                  { label: o.age, value: formatAge(read.age_seconds, m) },
                ]}
              />
              {files}
            </>
          );
        }
        return (
          <>
            <p className={s.historical}>
              <Tag tone="warning">{o.historical}</Tag>
            </p>
            {body}
            <SourceLine source={data.source} readAt={data.meta.generated_at} />
          </>
        );
      }}
    </ApiPanel>
  );
}

/**
 * Observation périodique (OBS-CODE du propriétaire, codage seul) : plusieurs passages, toujours historiques. La
 * dernière observation prouvée et la dernière tentative restent distinctes ; une dernière tentative non prouvée dit que
 * seul le propriétaire relance, sans reprise déduite ; le retard n'en devine pas la cause et n'efface jamais la
 * dernière observation prouvée. Aucun montant, aucun chemin ; seuls les codes de sortie, âges et compteurs sont des
 * nombres.
 */
function ObservationSeriesBody({ series }: { series: ObservationSeriesView }) {
  const { m } = useI18n();
  const o = m.observation;
  const t = o.series;
  const yesNo = (value: boolean) => (value ? o.yes : o.no);
  const reasons = (pass: ObservationPassView) => pass.refusals.map((r) => o.refusals[r]).join(" ; ");
  const proven = series.latest_proven;
  const attempt = series.latest_attempt;
  const separate = attempt !== null && (proven === null || attempt.started_at !== proven.started_at);
  const at = (value: string | null | undefined) =>
    value ? (
      <>
        <Time at={value} seconds /> {m.common.utc}
      </>
    ) : (
      "—"
    );
  const columns: Column<ObservationPassView>[] = [
    { id: "started", header: t.startedAt, cell: (p) => at(p.started_at) },
    { id: "ended", header: t.endedAt, cell: (p) => at(p.issue?.ended_at) },
    { id: "status", header: t.status, cell: (p) => t.statuses[p.status] },
    {
      id: "level",
      header: o.level,
      cell: (p) => (p.read ? o.levels[p.read.level] : "—"),
      priority: "low",
    },
    {
      id: "reasons",
      header: o.reasons,
      cell: (p) => (p.refusals.length > 0 ? reasons(p) : "—"),
      priority: "low",
    },
  ];
  const counters = (
    <KeyValues
      items={[
        { label: t.passesFound, value: String(series.passes_found) },
        { label: t.notRead(series.max_passes), value: String(series.passes_not_read) },
        { label: t.outOfPattern, value: String(series.files_out_of_pattern) },
        { label: t.finalDirEntries, value: String(series.final_dir_entries) },
        { label: t.period, value: t.periodValue(series.period_minutes) },
      ]}
    />
  );
  if (attempt === null) {
    return (
      <>
        <EmptyState title={t.none}>{t.noneDetail}</EmptyState>
        {counters}
      </>
    );
  }
  return (
    <>
      <p className={s.note}>{t.note}</p>
      {series.interrupted ? (
        <div className={s.unavailable} role="alert">
          <AlertOctagon size={16} aria-hidden="true" />
          <span>
            <strong>{t.interrupted}</strong>. {t.interruptedDetail}
          </span>
        </div>
      ) : null}
      {attempt.status === "PUBLISHING" ? (
        <div className={s.callout} role="status">
          <Info size={16} aria-hidden="true" />
          <span>
            <strong>{t.publishing}</strong>. {t.publishingDetail}
          </span>
        </div>
      ) : null}
      {series.archive_due ? (
        <div className={s.callout} data-tone="warning" role="status">
          <AlertTriangle size={16} aria-hidden="true" />
          <span>
            <strong>{t.archiveDue}</strong>. {t.archiveDueDetail(series.final_dir_entries)}
          </span>
        </div>
      ) : null}
      {series.freshness === "LATE" && series.silence_seconds !== null ? (
        <div className={s.unavailable}>
          <AlertTriangle size={16} aria-hidden="true" />
          <span>
            <strong>{t.late(formatAge(series.silence_seconds, m), series.period_minutes)}</strong>{" "}
            {t.lateDetail}
          </span>
        </div>
      ) : null}
      <h3 className={s.seriesHeading}>{t.latestProven}</h3>
      {proven?.read ? (
        <KeyValues
          items={[
            {
              label: o.provenance,
              value: (
                <span className={s.inline}>
                  {proven.data_origin ? <OriginBadge origin={proven.data_origin} /> : "—"}
                  {proven.read.account ? <span>{proven.read.account}</span> : null}
                </span>
              ),
            },
            {
              label: o.level,
              value: (
                <strong>{proven.read.complete ? o.complete : o.partial(o.levels[proven.read.level])}</strong>
              ),
            },
            { label: o.balanceRead, value: yesNo(proven.read.balance_read) },
            { label: o.amount, value: o.amountNotAvailable },
            { label: o.endedAt, value: at(proven.read.observed_at) },
            { label: o.age, value: t.ago(formatAge(proven.read.age_seconds, m)) },
          ]}
        />
      ) : (
        <p className={s.listText}>{t.noProven}</p>
      )}
      {separate ? (
        <>
          <h3 className={s.seriesHeading}>{t.latestAttempt}</h3>
          <KeyValues
            items={[
              { label: t.status, value: t.statuses[attempt.status] },
              {
                label: o.proof,
                value: attempt.issue ? o.outcome(attempt.issue.outcome, attempt.issue.exit_code) : "—",
              },
              { label: t.startedAt, value: at(attempt.started_at) },
              { label: t.endedAt, value: at(attempt.issue?.ended_at) },
              ...(attempt.refusals.length > 0 ? [{ label: o.reasons, value: reasons(attempt) }] : []),
            ]}
          />
        </>
      ) : null}
      <DataTable
        rows={[...series.history]}
        columns={columns}
        rowKey={(p) => p.started_at}
        caption={t.history(series.max_passes)}
      />
      {counters}
    </>
  );
}

/**
 * Écran « Services et intégrité » en mode opérationnel : les routes existantes /services et /integrity de l'API
 * locale, rien d'autre (décision du propriétaire du 2026-12-17, 21:42 : raccordement progressif, pas de refonte).
 * Mêmes règles que la vue d'ensemble : une lecture manquée reste indisponible, jamais zéro ni maquette, et l'arrêt
 * d'urgence est un état, sans commande.
 */
export function SystemHealth() {
  const { m } = useI18n();
  const services = useApiServices();
  const integrity = useApiIntegrity();
  const observation = useApiObservation();
  const reads = [services, integrity];
  const pending = reads.every((q) => q.isPending);
  const issues = collectIssues(m, { services, integrity });
  const readAt = latestRead(reads);
  const down = reads.every((q) => q.isError);
  const compact = useMediaQuery("(max-width: 767px)");
  const shared = { compact, quiet: down };

  return (
    <>
      <PageHeader title={m.system.title} />
      <p className={s.note}>{m.system.sourceNote}</p>
      {pending ? (
        <Skeleton rows={8} />
      ) : (
        <div className={s.grid}>
          <Priorities issues={issues} readAt={readAt} down={down} />
          <div className={`${s.span4} ${s.stack}`}>
            <ProtectionsPanel query={integrity} quiet={down} />
          </div>
          <div className={`${s.span8} ${s.stack}`}>
            <ServicesPanel query={services} shared={shared} />
            <IntegrityPanel query={integrity} shared={shared} />
            <QueuesPanel query={integrity} shared={shared} />
          </div>
          <div className={s.span12}>
            <ObservationPanel query={observation} shared={shared} />
          </div>
        </div>
      )}
    </>
  );
}
