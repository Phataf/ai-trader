import type { KillSwitchView, ResponseMeta } from "@/api/generated";
import { useI18n } from "@/i18n";
import s from "./screens.module.css";
import { shownLevel } from "./stopReading";

/**
 * L'arrêt d'urgence de la simulation vit dans un fichier que l'API ne lit pas. Seul ce que la base enregistre est
 * montré : un arrêt actif, même ancien, ou « aucun arrêt » avec l'heure qui le confirme. Son silence ne prouve rien.
 */
export function stopNotRead(meta: ResponseMeta, stop: KillSwitchView): boolean {
  if (meta.environment !== "SIMULATION") return false;
  const level = shownLevel(stop);
  return level === null || (level === "NONE" && !stop.service_beat_at);
}

/** Sur une base de simulation seulement : où se trouve l'arrêt, et la commande qui le dit. */
export function SimulationStopNote({ meta }: { meta: ResponseMeta }) {
  const { m } = useI18n();
  if (meta.environment !== "SIMULATION") return null;
  return (
    <p className={s.note}>
      {m.health.simulationStop.note}{" "}
      <code className="mono">uv run --no-sync traderia kill-switch status --simulation</code>
    </p>
  );
}
