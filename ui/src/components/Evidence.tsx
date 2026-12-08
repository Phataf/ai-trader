import { OriginBadge, Tag, UntrustedTag } from "@/components/Badges";
import { EvidenceValue } from "@/components/Figures";
import type { EvidenceItem } from "@/domain/types";
import { useI18n } from "@/i18n";
import s from "@/screens/screens.module.css";

/**
 * Evidence of a decision. Admitted items come first; an item excluded at the instant of the decision (a news item
 * still in quarantine, for example) stays visible for context, marked as such with the reason of its exclusion, and
 * is never presented as a proof.
 */
export function EvidenceList({ items }: { items: EvidenceItem[] }) {
  const { m } = useI18n();
  const ordered = [
    ...items.filter((e) => e.admission === "ADMITTED"),
    ...items.filter((e) => e.admission !== "ADMITTED"),
  ];
  return (
    <ul className={s.evidence}>
      {ordered.map((e) => {
        const excluded = e.admission !== "ADMITTED";
        return (
          <li key={e.label} className={s.evidenceItem} data-excluded={excluded || undefined}>
            <span>{e.label}</span>
            <EvidenceValue value={e.value} className={s.evidenceValue} />
            <span className={s.evidenceMeta}>
              {excluded ? <Tag tone="warning">{m.decisions.excluded}</Tag> : null}
              {e.source}
              <OriginBadge origin={e.data_origin} />
              {e.untrusted ? <UntrustedTag /> : null}
            </span>
            {excluded && e.exclusion_reason ? (
              <span className={s.exclusionReason}>{e.exclusion_reason}</span>
            ) : null}
          </li>
        );
      })}
    </ul>
  );
}
