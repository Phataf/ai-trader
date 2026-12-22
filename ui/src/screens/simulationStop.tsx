import type { KillSwitchView, ResponseMeta } from "@/api/generated";
import { useI18n } from "@/i18n";
import s from "./screens.module.css";

/**
 * L'arrêt d'urgence de la simulation vit dans un fichier que l'API ne lit pas : la base ne dit rien de lui. Seul un
 * arrêt qu'elle enregistre reste montré ; son silence, ou un niveau « aucun », ne prouve rien.
 */
export function stopNotRead(meta: ResponseMeta, stop: KillSwitchView): boolean {
  if (meta.environment !== "SIMULATION") return false;
  return !(stop.availability === "AVAILABLE" && stop.level !== null && stop.level !== "NONE");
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
