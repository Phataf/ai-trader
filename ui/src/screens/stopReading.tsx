import type { ReactNode } from "react";
import type { KillSwitchView, ResponseMeta } from "@/api/generated";
import { AvailabilityTag } from "@/components/Badges";
import { Time } from "@/components/Figures";
import { useI18n } from "@/i18n";
import type { Messages } from "@/i18n/fr";
import s from "./screens.module.css";

/** Le niveau à montrer : lu, ou actif et ancien. « Aucun arrêt » n'est jamais montré ancien. */
export function shownLevel(stop: KillSwitchView): string | null {
  if (stop.level === null) return null;
  if (stop.availability === "AVAILABLE") return stop.level;
  return stop.availability === "STALE" && stop.level !== "NONE" ? stop.level : null;
}

export function levelName(level: string, m: Messages): string {
  return (m.overview.killSwitchLevel as Record<string, string>)[level] ?? level;
}

/** Le niveau écrit, avec sa mention d'ancienneté quand le service ne le confirme plus. */
export function StopLevel({ stop, level }: { stop: KillSwitchView; level: string }) {
  const { m } = useI18n();
  return (
    <>
      <strong>{levelName(level, m)}</strong>
      {stop.availability === "STALE" ? (
        <>
          {" "}
          <AvailabilityTag availability="STALE" />
        </>
      ) : null}
    </>
  );
}

/** « Confirmé à » d'un niveau lu, « Dernier signe du service » d'un arrêt ancien : jamais l'un pour l'autre. */
export function stopBeatItems(
  stop: KillSwitchView,
  m: Messages,
  unread: boolean,
): { label: string; value: ReactNode }[] {
  if (unread || shownLevel(stop) === null || !stop.service_beat_at) return [];
  return [
    {
      label: stop.availability === "STALE" ? m.health.stopLastSign : m.health.stopConfirmedAt,
      value: <Time at={stop.service_beat_at} seconds />,
    },
  ];
}

/**
 * Un état que le service de contrôle ne confirme pas peut être en retard sur l'arrêt réel. En simulation,
 * `SimulationStopNote` le dit déjà.
 */
export function StopDoubtNote({ meta, stop }: { meta: ResponseMeta; stop: KillSwitchView }) {
  const { m } = useI18n();
  if (meta.environment === "SIMULATION") return null;
  if (stop.availability !== "STALE" && stop.availability !== "UNKNOWN") return null;
  return <p className={s.note}>{m.health.stopDoubt}</p>;
}
