/**
 * /lab en mode opérationnel : séances simulées lues par /api/v1/simulations, en R seulement, jamais une mesure XM.
 * - La mention « séance simulée — aucune mesure XM » reste visible ; chaque séance porte sa provenance SIMULATED.
 * - Un fichier refusé : son nom (ou « nom non affiché ») et une raison en clair, jamais un chiffre.
 * - Au-delà de la limite : « N fichiers non lus », jamais une troncature silencieuse.
 * - Expériences, stratégies et connaissances : aucune source opérationnelle, dit explicitement.
 */
import { FlaskConical } from "lucide-react";
import type { SimulatedSessionView, SimulationsResponse } from "@/api/generated";
import { useApiSimulations } from "@/api/hooks";
import { AvailabilityTag } from "@/components/Badges";
import { Time } from "@/components/Figures";
import { EmptyState, PageHeader, Panel } from "@/components/Panel";
import { useI18n } from "@/i18n";
import { formatAmount } from "@/lib/decimal";
import { ApiPanel, SourceLine } from "./HealthOverview";
import s from "./screens.module.css";

function R({ value, signed = false }: { value: string; signed?: boolean }) {
  const { locale } = useI18n();
  return <span className="num">{formatAmount(value, { digits: 2, signed, locale })} R</span>;
}

/**
 * The only date a simulated session carries: its latest close, in UTC, a simulated time and never the report's
 * freshness. Without a closed trade, says so; never a date taken from the file or the reading.
 */
function LastClose({ session }: { session: SimulatedSessionView }) {
  const { m } = useI18n();
  const last = session.trades.reduce<string | null>(
    (latest, trade) =>
      latest === null || Date.parse(trade.closed_at) > Date.parse(latest) ? trade.closed_at : latest,
    null,
  );
  if (last === null) return <span className="faint">{m.simulations.noClose}</span>;
  return (
    <>
      <Time at={last} /> {m.common.utc}
    </>
  );
}

function SessionsTable({ data }: { data: SimulationsResponse }) {
  const { m } = useI18n();
  const t = m.simulations;
  return (
    <table className={s.metricTable}>
      <caption className="visually-hidden">{t.sessions}</caption>
      <thead>
        <tr>
          <th scope="col">{t.file}</th>
          <th scope="col">{t.market}</th>
          <th scope="col">{t.strategies}</th>
          <th scope="col">{t.orders}</th>
          <th scope="col">{t.trades}</th>
          <th scope="col">{t.totalR}</th>
          <th scope="col">{t.drawdownR}</th>
          <th scope="col">{t.lastClose}</th>
        </tr>
      </thead>
      <tbody>
        {data.sessions.map((session) => (
          <tr key={session.file}>
            <th scope="row">
              <span className="mono">{session.file}</span>
            </th>
            <td>{`${session.symbol} · ${session.timeframe}`}</td>
            <td>{session.strategies.map((st) => `${st.strategy_id} ${st.version}`).join(", ")}</td>
            <td className="num">{`${session.intents} · ${session.signed} · ${session.sent}`}</td>
            <td className="num">{session.trade_count}</td>
            <td>
              <R value={session.total_r} signed />
            </td>
            <td>
              <R value={session.max_drawdown_r} />
            </td>
            <td>
              <LastClose session={session} />
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function RefusedTable({ data }: { data: SimulationsResponse }) {
  const { m } = useI18n();
  const t = m.simulations;
  return (
    <table className={s.metricTable}>
      <caption className="visually-hidden">{t.refused}</caption>
      <thead>
        <tr>
          <th scope="col">{t.file}</th>
          <th scope="col">{t.reason}</th>
        </tr>
      </thead>
      <tbody>
        {data.refused.map((file, index) => (
          <tr key={file.file ?? `hidden-${index}`}>
            <th scope="row">
              {file.file ? (
                <span className="mono">{file.file}</span>
              ) : (
                <span className="faint">{t.nameHidden}</span>
              )}
            </th>
            <td>{t.reasons[file.reason] ?? file.reason}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function LabOperational() {
  const { m } = useI18n();
  const t = m.simulations;
  const query = useApiSimulations();
  return (
    <>
      <PageHeader title={m.lab.title} />
      <p className={s.note} role="note">
        <FlaskConical size={15} aria-hidden="true" /> {t.mention}
      </p>
      <p className={s.note}>{t.note}</p>
      <div className={s.grid}>
        <div className={s.span12}>
          <ApiPanel title={t.title} query={query} id="lab-sessions" origin="SIMULATED">
            {(data) => {
              const empty = data.sessions.length === 0 && data.refused.length === 0;
              return (
                <div className={s.stack}>
                  {data.availability === "UNAVAILABLE" ? (
                    <p className={s.listText}>
                      <AvailabilityTag availability={data.availability} /> {t.unreadableFolder}
                    </p>
                  ) : !empty ? null : data.availability === "NOT_DEPLOYED" ? (
                    <EmptyState title={t.noFolder} />
                  ) : (
                    <EmptyState title={t.none}>{t.folderRead}</EmptyState>
                  )}
                  {data.sessions.length > 0 ? (
                    <>
                      <SessionsTable data={data} />
                      <p className={s.note}>{t.freshnessUnknown}</p>
                    </>
                  ) : null}
                  {data.refused.length > 0 ? (
                    <>
                      <h3 className={s.sectionTitle}>{t.refused}</h3>
                      <RefusedTable data={data} />
                    </>
                  ) : null}
                  {data.unread_files > 0 ? (
                    <p className={s.note}>{t.unread(data.unread_files, data.max_files)}</p>
                  ) : null}
                  {data.ignored_entries > 0 ? (
                    <p className={s.note}>{t.ignored(data.ignored_entries)}</p>
                  ) : null}
                  <SourceLine source={data.source} readAt={data.meta.generated_at} />
                </div>
              );
            }}
          </ApiPanel>
        </div>
        <div className={s.span12}>
          <Panel title={t.rest} id="lab-rest">
            <p className={s.note}>{m.common.noOperationalSource}</p>
            <p className={s.note}>{m.common.noXmData}</p>
          </Panel>
        </div>
      </div>
    </>
  );
}
