import type { KillSwitchState } from "@/domain/types";
import type { Messages } from "@/i18n/fr";

/**
 * The level when the state is read, or an active stop read long ago, said as old; otherwise the availability, named
 * (« Non déployée »), never « Inactif ».
 */
export function killSwitchText(state: KillSwitchState, m: Messages): string {
  if (state.availability === "AVAILABLE") return m.overview.killSwitchLevel[state.level];
  if (state.availability === "STALE" && state.level !== null && state.level !== "NONE")
    return `${m.overview.killSwitchLevel[state.level]}${m.health.issue.killSwitchOld}`;
  return m.health.availability[state.availability];
}
