import {
  AlertOctagon,
  AlertTriangle,
  Check,
  CheckCircle2,
  CircleDashed,
  CircleHelp,
  Clock,
  Info,
  MinusCircle,
} from "lucide-react";
import { Button, OverlayArrow, Tooltip, TooltipTrigger } from "react-aria-components";
import type { Availability } from "@/api/generated";
import type { DataOrigin, ServiceState, Severity, TraderId } from "@/domain/types";
import { useI18n } from "@/i18n";
import { useClockQualified } from "@/lib/clock";
import s from "./Badges.module.css";

/** Provenance tag carried by every figure block: short code, full meaning on hover or focus. */
export function OriginBadge({ origin }: { origin: DataOrigin }) {
  const { m } = useI18n();
  const label = m.origin[origin];
  return (
    <TooltipTrigger delay={350}>
      <Button
        className={s.origin}
        data-origin={origin}
        aria-label={`${label.short}, provenance : ${label.long}`}
      >
        {label.short}
      </Button>
      <Tooltip className={s.tooltip} offset={6}>
        <OverlayArrow>
          <svg width={8} height={8} viewBox="0 0 8 8" aria-hidden="true">
            <path d="M0 0 L4 4 L8 0" />
          </svg>
        </OverlayArrow>
        {label.long}
      </Tooltip>
    </TooltipTrigger>
  );
}

const SEVERITY_ICON = { INFO: Info, WARNING: AlertTriangle, CRITICAL: AlertOctagon } as const;

export function SeverityTag({ severity }: { severity: Severity }) {
  const { m } = useI18n();
  const Icon = SEVERITY_ICON[severity];
  return (
    <span className={s.status} data-tone={severity.toLowerCase()}>
      <Icon size={14} strokeWidth={2} aria-hidden="true" />
      {m.severity[severity]}
    </span>
  );
}

const SERVICE_ICON = {
  ok: CheckCircle2,
  degraded: AlertTriangle,
  down: AlertOctagon,
  pending: CircleDashed,
} as const;

export function ServiceTag({ state }: { state: ServiceState }) {
  const { m } = useI18n();
  const Icon = SERVICE_ICON[state];
  return (
    <span className={s.status} data-tone={state}>
      <Icon size={14} strokeWidth={2} aria-hidden="true" />
      {m.service[state]}
    </span>
  );
}

/** Trader identity: letter in its series colour plus the name, never colour alone. */
export function TraderTag({ trader, withName = true }: { trader: TraderId; withName?: boolean }) {
  const letter = trader.slice(-1).toUpperCase();
  return (
    <span className={s.trader} data-trader={trader}>
      <span className={s.traderMark} aria-hidden="true">
        {letter}
      </span>
      {withName ? <span>Trader {letter}</span> : <span className="visually-hidden">Trader {letter}</span>}
    </span>
  );
}

export function Tag({
  children,
  tone = "neutral",
}: {
  children: React.ReactNode;
  tone?: "neutral" | "accent" | "good" | "warning" | "critical" | "muted";
}) {
  return (
    <span className={s.tag} data-tone={tone}>
      {children}
    </span>
  );
}

export function UntrustedTag() {
  const { m } = useI18n();
  return (
    <span className={s.untrusted} title={m.decisions.untrusted}>
      <MinusCircle size={12} aria-hidden="true" />
      untrusted
    </span>
  );
}

const AVAILABILITY = {
  AVAILABLE: { icon: Check, tone: "info" },
  STALE: { icon: AlertTriangle, tone: "warning" },
  UNKNOWN: { icon: CircleHelp, tone: "pending" },
  UNAVAILABLE: { icon: AlertOctagon, tone: "critical" },
  NOT_DEPLOYED: { icon: CircleDashed, tone: "pending" },
} as const;

/**
 * State of a datum (read, stale, unknown, unavailable, not deployed), not of the thing it describes. Even a fresh
 * read stays neutral: green is kept for a demonstrated state (a running service, a verified chain).
 */
export function AvailabilityTag({ availability }: { availability: Availability }) {
  const { m } = useI18n();
  const qualified = useClockQualified();
  // Tant que l'horloge n'est pas qualifiée (D3), une lecture réussie n'est jamais présentée comme fraîche.
  const unqualified = availability === "AVAILABLE" && !qualified;
  const { icon: Icon, tone } = unqualified
    ? { icon: Clock, tone: "pending" as const }
    : AVAILABILITY[availability];
  return (
    <span className={s.status} data-tone={tone}>
      <Icon size={14} strokeWidth={2} aria-hidden="true" />
      {unqualified ? m.clock.availableUnqualified : m.health.availability[availability]}
    </span>
  );
}
