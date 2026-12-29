/**
 * Summary of the cycle on the fake broker, at the head of /simulation. Read only, and shown only when the
 * chain is read from a simulation database.
 * Rules:
 * - it says « SIMULÉ », and that it is not the XM demo account;
 * - this screen reads no alert: that is not « no alert »;
 * - a heartbeat belongs to a service role, never to a session; none is « non enregistré », unread is
 *   « non lu »; its freshness is the one the API states, never a threshold of this screen;
 * - a session without a written end is never said to run;
 * - the missing steps are fixed sentences: the change that builds a step removes its sentence and its test
 *   line.
 */
import { useApiServiceSessions, useApiServices, useApiSimulationChain } from "@/api/hooks";
import { AvailabilityTag, Tag } from "@/components/Badges";
import { Time } from "@/components/Figures";
import { KeyValues, Panel } from "@/components/Panel";
import { useI18n } from "@/i18n";
import s from "./screens.module.css";

const ROLES = ["tia_control", "tia_exec"] as const;

function latest(instants: readonly string[]): string | null {
  let found: string | null = null;
  for (const at of instants) if (found === null || Date.parse(at) > Date.parse(found)) found = at;
  return found;
}

function LastSession() {
  const { m } = useI18n();
  const t = m.mvp.simulation.cycle;
  const query = useApiServiceSessions();
  if (query.isPending) return <span className="faint">{t.reading}</span>;
  const data = query.isError ? undefined : query.data;
  if (!data || data.problem !== null || data.availability !== "AVAILABLE")
    return <span className="faint">{t.unreadSession}</span>;
  const startedAt = latest(data.sessions.map((x) => x.started_at));
  const last = data.sessions.find((x) => x.started_at === startedAt);
  return last ? (
    <span className="mono">{last.account_ref}</span>
  ) : (
    <span className="faint">{t.noSession}</span>
  );
}

function Heartbeat({ role }: { role: (typeof ROLES)[number] }) {
  const { m } = useI18n();
  const t = m.mvp.simulation.cycle;
  const query = useApiServices();
  if (query.isPending) return <span className="faint">{t.reading}</span>;
  const data = query.isError ? undefined : query.data;
  const row = data?.services.find((x) => x.service === role);
  if (!data || data.meta.database !== "AVAILABLE" || row?.availability === "UNAVAILABLE")
    return <span className="faint">{t.unreadBeat}</span>;
  if (!row?.heartbeat_at) return <span className="faint">{t.noBeat}</span>;
  return (
    <>
      <Time at={row.heartbeat_at} seconds /> <AvailabilityTag availability={row.availability} />
    </>
  );
}

export function CycleSummary() {
  const { m } = useI18n();
  const t = m.mvp.simulation.cycle;
  const query = useApiSimulationChain();
  const data = query.isError ? undefined : query.data;
  if (data?.availability !== "AVAILABLE" || data.meta.environment !== "SIMULATION") return null;
  const lastIntent = latest(data.chains.map((c) => c.intent.created_at));
  return (
    <Panel title={t.panel} id="cycle-summary">
      <p className={s.note} role="note">
        <span data-provenance="">
          <Tag tone="neutral">{m.mvp.serviceSessions.mark}</Tag>
        </span>{" "}
        {t.notXm}
      </p>
      <KeyValues
        items={[
          { label: t.sourceLabel, value: t.source },
          { label: t.lastSession, value: <LastSession /> },
          { label: t.readAt, value: <Time at={data.meta.generated_at} seconds /> },
          {
            label: t.lastIntent,
            value:
              lastIntent === null ? (
                <span className="faint">{t.noIntent}</span>
              ) : (
                <Time at={lastIntent} seconds />
              ),
          },
          ...ROLES.map((role) => ({ label: t.beat(role), value: <Heartbeat role={role} /> })),
        ]}
      />
      <p className={s.note}>{t.noAlertRead}</p>
      <h3 className={s.listTitle}>{t.missingTitle}</h3>
      <ul>
        {t.missing.map((sentence) => (
          <li key={sentence}>{sentence}</li>
        ))}
      </ul>
    </Panel>
  );
}
