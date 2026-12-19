import type { UseQueryResult } from "@tanstack/react-query";
import { AlertOctagon, Inbox, Lock } from "lucide-react";
import type { ReactNode } from "react";
import { Button, ToggleButton, ToggleButtonGroup } from "react-aria-components";
import { NoOperationalSourceError } from "@/data/operationalSource";
import type { DataOrigin, Sourced } from "@/domain/types";
import { useI18n } from "@/i18n";
import { OriginBadge } from "./Badges";
import { Time } from "./Figures";
import s from "./Panel.module.css";

interface PanelProps {
  title: ReactNode;
  origin?: DataOrigin;
  asOf?: string;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
  flush?: boolean;
  id?: string;
}

/** A titled work area. Provenance and valuation instant sit in the header of every block of figures. */
export function Panel({
  title,
  origin,
  asOf,
  actions,
  children,
  className = "",
  flush = false,
  id,
}: PanelProps) {
  const headingId = id ? `${id}-title` : undefined;
  return (
    <section className={`${s.panel} ${className}`} aria-labelledby={headingId} id={id}>
      <header className={s.head}>
        <h2 className={s.title} id={headingId}>
          {title}
        </h2>
        <div className={s.meta}>
          {asOf ? (
            <span className={s.asOf}>
              <Time at={asOf} />
            </span>
          ) : null}
          {origin ? <OriginBadge origin={origin} /> : null}
          {actions}
        </div>
      </header>
      <div className={flush ? s.bodyFlush : s.body}>{children}</div>
    </section>
  );
}

export function PageHeader({ title, children }: { title: ReactNode; children?: ReactNode }) {
  return (
    <div className={s.pageHeader}>
      <h1 className={s.pageTitle}>{title}</h1>
      {children ? <div className={s.pageTools}>{children}</div> : null}
    </div>
  );
}

export function EmptyState({
  title,
  children,
  icon = "inbox",
}: {
  title: string;
  children?: ReactNode;
  icon?: "inbox" | "lock";
}) {
  const Icon = icon === "lock" ? Lock : Inbox;
  return (
    <div className={s.empty} role="status">
      <Icon size={20} strokeWidth={1.6} aria-hidden="true" />
      <p className={s.emptyTitle}>{title}</p>
      {children ? <div className={s.emptyText}>{children}</div> : null}
    </div>
  );
}

/**
 * An action that is not operational yet. It is shown disabled with its reason in plain text (a disabled button
 * cannot carry a hover tooltip reliably) and never simulates a success.
 */
export function PendingAction({
  label,
  milestone,
  icon,
}: {
  label: string;
  milestone: string;
  icon?: ReactNode;
}) {
  const { m } = useI18n();
  return (
    <span className={s.pending}>
      <Button className={s.button} isDisabled>
        {icon}
        {label}
      </Button>
      <span className={s.pendingNote}>{m.common.unavailableUntil(milestone)}</span>
    </span>
  );
}

export function Skeleton({ rows = 4 }: { rows?: number }) {
  return (
    <div className={s.skeleton} aria-hidden="true" data-skeleton>
      {Array.from({ length: rows }, (_, i) => (
        // biome-ignore lint/suspicious/noArrayIndexKey: static placeholder rows
        <span key={i} style={{ width: `${92 - ((i * 17) % 40)}%` }} />
      ))}
    </div>
  );
}

/** Operational mode, view without a real source yet: says so, never shows fixtures or zeros. */
export function NoOperationalSource() {
  const { m } = useI18n();
  return (
    <EmptyState title={m.common.noOperationalSource} icon="lock">
      <p>{m.common.noXmData}</p>
      <p>{m.common.noOperationalSourceDetail}</p>
    </EmptyState>
  );
}

/** Renders loading and error states of a sourced query; children receive the data and its provenance. */
export function Loaded<T>({
  query,
  children,
  rows,
}: {
  query: UseQueryResult<Sourced<T>>;
  children: (data: T, meta: Sourced<T>) => ReactNode;
  rows?: number;
}) {
  if (query.isPending) return <Skeleton rows={rows} />;
  if (query.isError && query.error instanceof NoOperationalSourceError) return <NoOperationalSource />;
  if (query.isError)
    return (
      <div className={s.error} role="alert">
        <AlertOctagon size={16} aria-hidden="true" />
        Lecture impossible : {query.error.message}. Les données affichées ailleurs restent valables.
      </div>
    );
  return <>{children(query.data.data, query.data)}</>;
}

export function Segmented<K extends string>({
  label,
  options,
  value,
  onChange,
}: {
  label: string;
  options: { id: K; label: string }[];
  value: K;
  onChange: (value: K) => void;
}) {
  return (
    <ToggleButtonGroup
      aria-label={label}
      className={s.segmented}
      selectionMode="single"
      disallowEmptySelection
      selectedKeys={[value]}
      onSelectionChange={(keys) => {
        const [first] = [...keys];
        if (first !== undefined) onChange(first as K);
      }}
    >
      {options.map((o) => (
        <ToggleButton key={o.id} id={o.id} className={s.segment}>
          {o.label}
        </ToggleButton>
      ))}
    </ToggleButtonGroup>
  );
}

/** Horizontal gauge: used / max, with the figures in text (never the bar alone). */
export function Meter({
  label,
  fraction,
  valueText,
  tone = "auto",
}: {
  label: ReactNode;
  fraction: number;
  valueText: ReactNode;
  tone?: "auto" | "neutral";
}) {
  const clamped = Math.max(0, Math.min(1, fraction));
  const level =
    tone === "neutral" ? "neutral" : clamped >= 0.9 ? "critical" : clamped >= 0.7 ? "warning" : "ok";
  return (
    <div className={s.meter}>
      <div className={s.meterHead}>
        <span className={s.meterLabel}>{label}</span>
        <span className={s.meterValue}>{valueText}</span>
      </div>
      <div className={s.meterTrack} data-level={level}>
        <span style={{ transform: `scaleX(${clamped})` }} />
      </div>
    </div>
  );
}

export function KeyValues({ items }: { items: { label: ReactNode; value: ReactNode }[] }) {
  return (
    <dl className={s.kv}>
      {items.map((item, i) => (
        // biome-ignore lint/suspicious/noArrayIndexKey: static list in display order
        <div key={i} className={s.kvRow}>
          <dt>{item.label}</dt>
          <dd>{item.value}</dd>
        </div>
      ))}
    </dl>
  );
}

export const panelStyles = s;
