/**
 * Sessions of the simulated control service, read from the audit journal of a simulation database. Read only.
 * Rules:
 * - a session without a written end is « sans fin écrite », never finished: it may be running or cut;
 * - limits that were not read are « inconnues », which is not « aucune »;
 * - the limits touched during the session, even lifted since, are told apart from those still active at its end;
 * - a journal that cannot be verified or read gives its reason and no session.
 */
import type { ServiceSessionsResponse, ServiceSessionView } from "@/api/generated";
import { useApiServiceSessions } from "@/api/hooks";
import { Tag } from "@/components/Badges";
import { Time } from "@/components/Figures";
import { ScrollRegion } from "@/components/ScrollRegion";
import { useI18n } from "@/i18n";
import { ApiPanel } from "./HealthOverview";
import s from "./screens.module.css";

/** One line of the limits cell. `rules` is undefined without a written end, null when not known. */
function LimitLine({
  field,
  label,
  rules,
}: {
  field: "touched" | "limits";
  label: string;
  rules: readonly string[] | null | undefined;
}) {
  const { m } = useI18n();
  const t = m.mvp.serviceSessions;
  return (
    <div data-line={field}>
      <span className="faint">{label} : </span>
      <span data-field={field}>
        {rules === undefined ? (
          <span className="faint">—</span>
        ) : rules === null ? (
          <span className="faint">{t.unknownLimits}</span>
        ) : rules.length === 0 ? (
          t.noLimit
        ) : (
          <span className="mono">{rules.join(", ")}</span>
        )}
      </span>
    </div>
  );
}

function Row({ session }: { session: ServiceSessionView }) {
  const { m } = useI18n();
  const t = m.mvp.serviceSessions;
  const { end_kind: kind, ended_at: ended, stop_requested_at: stop } = session;
  const none = <span className="faint">—</span>;
  return (
    <tr data-session={session.account_ref}>
      <th scope="row">
        <span className="mono">{session.account_ref}</span>{" "}
        <span data-provenance="">
          <Tag tone="neutral">{t.mark}</Tag>
        </span>
      </th>
      <td data-field="started">
        <Time at={session.started_at} seconds />
      </td>
      <td data-field="stop">
        {stop === null ? <span className="faint">{t.noStop}</span> : <Time at={stop} seconds />}
      </td>
      <td data-field="ended">
        {ended === null ? <span className="faint">{t.noEnd}</span> : <Time at={ended} seconds />}
      </td>
      <td data-field="kind">{kind === null ? none : t.endKind[kind]}</td>
      <td data-field="limits-lines">
        <LimitLine
          field="touched"
          label={t.touchedLimits}
          rules={kind === null ? undefined : (session.limits_touched ?? null)}
        />
        <LimitLine
          field="limits"
          label={t.activeLimits}
          rules={kind === null ? undefined : (session.limits ?? null)}
        />
      </td>
    </tr>
  );
}

function Body({ data }: { data: ServiceSessionsResponse }) {
  const { m } = useI18n();
  const t = m.mvp.serviceSessions;
  if (data.problem !== null) return <p className={s.note}>{t.unreadable(t.problem[data.problem])}</p>;
  if (data.availability !== "AVAILABLE")
    return (
      <p className={s.note}>
        {data.availability === "NOT_DEPLOYED" ? m.mvp.notDeployed : m.health.availability[data.availability]}
      </p>
    );
  if (data.sessions.length === 0) return <p className={s.note}>{t.noSession}</p>;
  return (
    <ScrollRegion label={m.mvp.scrollTable(t.caption)}>
      <table className={s.metricTable}>
        <caption className="visually-hidden">{t.caption}</caption>
        <thead>
          <tr>
            <th scope="col">{t.account}</th>
            <th scope="col">{t.started}</th>
            <th scope="col">{t.stop}</th>
            <th scope="col">{t.ended}</th>
            <th scope="col">{t.kind}</th>
            <th scope="col">{t.limits}</th>
          </tr>
        </thead>
        <tbody>
          {data.sessions.map((session) => (
            <Row key={session.account_ref} session={session} />
          ))}
        </tbody>
      </table>
    </ScrollRegion>
  );
}

export function ServiceSessionsPanel() {
  const { m } = useI18n();
  const query = useApiServiceSessions();
  return (
    <ApiPanel title={m.mvp.serviceSessions.panel} query={query} id="service-sessions">
      {(data) => <Body data={data} />}
    </ApiPanel>
  );
}
