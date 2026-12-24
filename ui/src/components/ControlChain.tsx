import { Ban, Check, CircleQuestionMark, Minus, TriangleAlert, X } from "lucide-react";
import type { ControlChain as Chain, ChainStation, StationState } from "@/domain/types";
import { useI18n } from "@/i18n";
import s from "./ControlChain.module.css";

const STATIONS: ChainStation[] = ["intent", "risk", "compliance", "command", "execution"];

function StationIcon({ state }: { state: StationState }) {
  if (state === "passed" || state === "reduced")
    return <Check size={10} strokeWidth={3} aria-hidden="true" />;
  if (state === "refused") return <X size={10} strokeWidth={3} aria-hidden="true" />;
  if (state === "pending") return <span className={s.pulse} aria-hidden="true" />;
  if (state === "not_executed") return <Ban size={10} strokeWidth={2.5} aria-hidden="true" />;
  if (state === "uncertain") return <TriangleAlert size={10} strokeWidth={2.5} aria-hidden="true" />;
  if (state === "unknown") return <CircleQuestionMark size={10} strokeWidth={2.5} aria-hidden="true" />;
  return <Minus size={10} strokeWidth={2.5} aria-hidden="true" />;
}

/**
 * Signature element: the path every order takes, intent → Risk Engine → Compliance Engine → signed command →
 * execution (CLAUDE.md, absolute rule 5). Drawn as a line with stations; the line stops where the chain stops.
 */
export function ControlChain({ chain, compact = false }: { chain: Chain; compact?: boolean }) {
  const { m } = useI18n();
  const summary = STATIONS.map((st) => `${m.chain[st]} : ${m.chain[chain[st]]}`).join(", ");
  return (
    <ol className={s.chain} data-compact={compact || undefined} aria-label={`${m.chain.title}. ${summary}`}>
      {STATIONS.map((station, index) => {
        const state = chain[station];
        const next = STATIONS[index + 1];
        // The line is solid only up to a station known to have been reached.
        const reached = next ? chain[next] !== "skipped" && chain[next] !== "unknown" : false;
        return (
          <li key={station} className={s.station} data-state={state} aria-hidden="true">
            <span className={s.node}>
              <StationIcon state={state} />
            </span>
            {next ? <span className={s.segment} data-reached={reached || undefined} /> : null}
            {compact ? null : (
              <span className={s.label}>
                {m.chain[station]}
                <span className={s.stateText}>{m.chain[state]}</span>
              </span>
            )}
          </li>
        );
      })}
    </ol>
  );
}
