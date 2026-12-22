import { Fragment, type ReactNode } from "react";
import type { MandateRiskView, MandateView } from "@/api/generated";
import { Tag } from "@/components/Badges";
import { useI18n } from "@/i18n";
import g from "./governance.module.css";

type Accounts = Pick<
  MandateView | MandateRiskView,
  "account_refs" | "simulated_account_refs" | "withheld_account_refs"
>;

/** Comptes d'un mandat : ceux de session sont marqués « SIMULÉ » ; un compte non montré est dit, jamais tu. */
export function MandateAccounts({ mandate, empty }: { mandate: Accounts; empty: ReactNode }) {
  const { m } = useI18n();
  const parts: { key: string; node: ReactNode }[] = [];
  if (mandate.account_refs.length > 0) {
    parts.push({ key: "xm", node: <span className="mono">{mandate.account_refs.join(", ")}</span> });
  }
  for (const ref of mandate.simulated_account_refs) {
    parts.push({
      key: ref,
      node: (
        <span className={g.inline}>
          <span className="mono">{ref}</span>
          <Tag tone="neutral">{m.mvp.serviceSessions.mark}</Tag>
        </span>
      ),
    });
  }
  if (mandate.withheld_account_refs > 0) {
    const text = m.governance.withheldAccounts(mandate.withheld_account_refs);
    parts.push({ key: "withheld", node: <span>{text}</span> });
  }
  if (parts.length === 0) return empty;
  return parts.map(({ key, node }, index) => (
    <Fragment key={key}>
      {index > 0 ? ", " : null}
      {node}
    </Fragment>
  ));
}

/** Vrai quand il n'y a rien à dire des comptes : la légende d'un tableau n'ajoute alors aucun séparateur. */
export function noAccountToSay(mandate: Accounts): boolean {
  return (
    mandate.account_refs.length === 0 &&
    mandate.simulated_account_refs.length === 0 &&
    mandate.withheld_account_refs === 0
  );
}
