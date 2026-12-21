import type { KillSwitchState } from "@/domain/types";
import type { Messages } from "@/i18n/fr";

/** The level only when the state is read; otherwise the availability, named (« Non déployée »), never « Inactif ». */
export function killSwitchText(state: KillSwitchState, m: Messages): string {
  return state.availability === "AVAILABLE"
    ? m.overview.killSwitchLevel[state.level]
    : m.health.availability[state.availability];
}
