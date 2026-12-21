/**
 * Comptes et verrous (option O1 de l'étude multicomptes v2) : A, B, C, R, Labo et le compte réel, en lecture seule.
 * Rules:
 * - no input, form, select or action button: the screen shows states, it changes nothing;
 * - the list comes from `/account-units` (code constants); the « Déclaration » facet is matched here, by exact
 *   `account_ref`, against `/accounts`: « déclaré », « non déclaré », or « inconnue » when `/accounts` is missing,
 *   failed or its declaration file was not read — never « non déclaré » without a read;
 * - the real line shows its lock and its motives only, never a way to change them;
 * - an unknown value is named (« inconnu », « non évalué », « non disponible »), never zero.
 */
import type { UseQueryResult } from "@tanstack/react-query";
import { Lock } from "lucide-react";
import type { AccountsResponse, AccountUnitView, EvaluationState } from "@/api/generated";
import { useApiAccounts, useApiAccountUnits } from "@/api/hooks";
import { Tag } from "@/components/Badges";
import { EmptyState, KeyValues, PageHeader } from "@/components/Panel";
import { useDataSource } from "@/data/hooks";
import { useI18n } from "@/i18n";
import type { Messages } from "@/i18n/fr";
import { ApiPanel } from "./HealthOverview";
import s from "./screens.module.css";

export type Declaration = "DECLARED" | "NOT_DECLARED" | "UNKNOWN";

/** Exact match on `account_ref`; a failed, pending or unread declaration is « inconnue », never « non déclaré ». */
export function declarationOf(ref: string, accounts: UseQueryResult<AccountsResponse>): Declaration {
  if (!accounts.isSuccess) return "UNKNOWN";
  const read = accounts.data;
  if (read.declared_availability !== "AVAILABLE" && read.declared_availability !== "NOT_DEPLOYED")
    return "UNKNOWN";
  return read.accounts.some((a) => a.account_ref === ref && a.declared !== null)
    ? "DECLARED"
    : "NOT_DECLARED";
}

const DECLARATION_TONE = { DECLARED: "good", NOT_DECLARED: "warning", UNKNOWN: "muted" } as const;
const EVALUATION_TONE = { APPLIES: "critical", NOT_EVALUATED: "muted" } as const;

function unitName(unit: AccountUnitView, m: Messages): string {
  return unit.account_ref ?? m.accountUnits.realName;
}

function StateTable({
  caption,
  header,
  rows,
}: {
  caption: string;
  header: string;
  rows: { key: string; label: string; state: EvaluationState }[];
}) {
  const { m } = useI18n();
  return (
    <table className={s.metricTable}>
      <caption className="visually-hidden">{caption}</caption>
      <thead>
        <tr>
          <th scope="col">{header}</th>
          <th scope="col">{m.accountUnits.stateHeader}</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => (
          <tr key={row.key}>
            <th scope="row">
              <span className="mono">{row.key}</span> {row.label}
            </th>
            <td>
              <Tag tone={EVALUATION_TONE[row.state]}>{m.accountUnits.evaluation[row.state]}</Tag>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function UnitCard({ unit, accounts }: { unit: AccountUnitView; accounts: UseQueryResult<AccountsResponse> }) {
  const { m } = useI18n();
  const t = m.accountUnits;
  const name = unitName(unit, m);
  const headingId = `unit-${unit.account_ref ?? "real"}`;
  const declaration = unit.account_ref === null ? null : declarationOf(unit.account_ref, accounts);
  return (
    <article className={s.healthAccount} aria-labelledby={headingId} data-unit={unit.role}>
      <header className={s.healthAccountHead}>
        <h3 className={s.listTitle} id={headingId}>
          <span className={unit.account_ref === null ? undefined : "mono"}>{name}</span>
        </h3>
        {unit.real_lock ? (
          <Tag tone="critical">
            <Lock size={12} strokeWidth={2} aria-hidden="true" /> {t.locked}
          </Tag>
        ) : null}
      </header>
      <p className={s.note}>{t.role[unit.role]}</p>
      <KeyValues
        items={[
          { label: t.performanceView, value: unit.in_performance_view ? t.inView : t.outOfView },
          {
            label: t.declaration,
            value:
              declaration === null ? (
                <span className="faint">{t.notApplicable}</span>
              ) : (
                <Tag tone={DECLARATION_TONE[declaration]}>{t.declared[declaration]}</Tag>
              ),
          },
          { label: t.observation, value: t.observationState[unit.observation] },
          { label: t.mandate, value: <span className="faint">{t.mandateState[unit.mandate_state]}</span> },
          { label: t.budget, value: <span className="faint">{t.budgetUnavailable}</span> },
        ]}
      />
      {unit.real_lock ? (
        <>
          <StateTable
            caption={t.lockCaption}
            header={t.motiveHeader}
            rows={unit.real_lock.motives.map((x) => ({
              key: x.motive,
              label: t.motive[x.motive],
              state: x.state,
            }))}
          />
          <p className={s.note}>{t.lockNote}</p>
        </>
      ) : (
        <StateTable
          caption={t.qualificationCaption(name)}
          header={t.criterionHeader}
          rows={unit.qualification.map((x) => ({
            key: x.criterion,
            label: t.criterion[x.criterion],
            state: x.state,
          }))}
        />
      )}
    </article>
  );
}

function OperationalAccountUnits() {
  const { m } = useI18n();
  const units = useApiAccountUnits();
  const accounts = useApiAccounts();
  return (
    <>
      <PageHeader title={m.accountUnits.title} />
      <p className={s.note}>{m.accountUnits.intro}</p>
      <ApiPanel title={m.accountUnits.panel} query={units} id="account-units">
        {(data) => (
          <>
            <p className={s.note}>{data.note}</p>
            <div className={s.healthAccounts}>
              {data.units.map((unit) => (
                <UnitCard key={unit.role} unit={unit} accounts={accounts} />
              ))}
            </div>
          </>
        )}
      </ApiPanel>
    </>
  );
}

export function AccountUnitsScreen() {
  const { m } = useI18n();
  const { info } = useDataSource();
  if (!info.mock) return <OperationalAccountUnits />;
  return (
    <>
      <PageHeader title={m.accountUnits.title} />
      <EmptyState title={m.accountUnits.title} icon="lock">
        <p>{m.accountUnits.mockNote}</p>
      </EmptyState>
    </>
  );
}
