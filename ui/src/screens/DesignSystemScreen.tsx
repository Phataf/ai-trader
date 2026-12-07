import { FileSignature } from "lucide-react";
import { Button } from "react-aria-components";
import { OriginBadge, ServiceTag, SeverityTag, Tag, TraderTag, UntrustedTag } from "@/components/Badges";
import { ControlChain } from "@/components/ControlChain";
import { Amount, Exact, Percent } from "@/components/Figures";
import { EmptyState, Meter, PageHeader, Panel, PendingAction, panelStyles } from "@/components/Panel";
import type { ControlChain as Chain, Environment } from "@/domain/types";
import { useI18n } from "@/i18n";
import ds from "./designsystem.module.css";
import s from "./screens.module.css";

const SWATCHES: { group: string; tokens: string[] }[] = [
  {
    group: "Surfaces",
    tokens: ["--bg", "--bg-sunken", "--surface", "--surface-2", "--surface-3", "--line", "--line-strong"],
  },
  { group: "Texte et accent", tokens: ["--text", "--text-2", "--text-3", "--accent", "--focus"] },
  {
    group: "Séries (A, B, C, neutre)",
    tokens: ["--series-a", "--series-b", "--series-c", "--series-neutral"],
  },
  { group: "Gains et pertes", tokens: ["--pos", "--neg"] },
  { group: "États", tokens: ["--good", "--info", "--warning", "--serious", "--critical"] },
  { group: "Environnements", tokens: ["--env-sim", "--env-demo", "--env-real"] },
];

const TYPE_SCALE = [
  "--fs-3xl",
  "--fs-2xl",
  "--fs-xl",
  "--fs-lg",
  "--fs-md",
  "--fs-body",
  "--fs-sm",
  "--fs-xs",
  "--fs-2xs",
];

const CHAINS: { label: string; chain: Chain }[] = [
  {
    label: "Exécutée",
    chain: { intent: "passed", risk: "passed", compliance: "passed", command: "passed", execution: "passed" },
  },
  {
    label: "Taille réduite",
    chain: {
      intent: "passed",
      risk: "reduced",
      compliance: "passed",
      command: "passed",
      execution: "passed",
    },
  },
  {
    label: "Refus du Risk Engine",
    chain: {
      intent: "passed",
      risk: "refused",
      compliance: "skipped",
      command: "skipped",
      execution: "skipped",
    },
  },
  {
    label: "Refus de conformité",
    chain: {
      intent: "passed",
      risk: "passed",
      compliance: "refused",
      command: "skipped",
      execution: "skipped",
    },
  },
  {
    label: "Issue incertaine",
    chain: {
      intent: "passed",
      risk: "passed",
      compliance: "passed",
      command: "passed",
      execution: "pending",
    },
  },
];

const ENVIRONMENTS: { env: Environment; note: string }[] = [
  { env: "SIMULATION", note: "Bande hachurée violette : données simulées ou maquette, aucune mesure XM." },
  {
    env: "DEMO",
    note: "Bande ambre : compte de démonstration XM, argent fictif, mesures réelles du courtier.",
  },
  {
    env: "REAL",
    note: "Bande rouge et mention « argent réel » : spécimen seulement, le mode réel est verrouillé (ADR 0006).",
  },
];

export function DesignSystemScreen() {
  const { m } = useI18n();
  return (
    <>
      <PageHeader title="Design system" />
      <div className={s.grid}>
        <div className={s.span12}>
          <Panel title="Environnements">
            <div className={ds.envs}>
              {ENVIRONMENTS.map((e) => (
                <figure key={e.env} className={ds.env} data-env={e.env}>
                  <div className={ds.envBand} aria-hidden="true" />
                  <div className={ds.envBody}>
                    <span className={ds.envChip}>
                      <span className={ds.envDot} aria-hidden="true" />
                      {m.env[e.env]}
                      {e.env === "REAL" ? <strong> — {m.env.realWarning}</strong> : null}
                    </span>
                    <figcaption className={s.note}>{e.note}</figcaption>
                  </div>
                </figure>
              ))}
            </div>
          </Panel>
        </div>

        <div className={s.span7}>
          <Panel title="Couleurs (thème courant)">
            <div className={s.stack}>
              {SWATCHES.map((group) => (
                <div key={group.group}>
                  <h3 className={s.sectionTitle}>{group.group}</h3>
                  <ul className={ds.swatches}>
                    {group.tokens.map((token) => (
                      <li key={token} className={ds.swatch}>
                        <span
                          className={ds.chip}
                          style={{ background: `var(${token})` }}
                          aria-hidden="true"
                        />
                        <code>{token}</code>
                      </li>
                    ))}
                  </ul>
                </div>
              ))}
            </div>
          </Panel>
        </div>

        <div className={`${s.span5} ${s.stack}`}>
          <Panel title="Typographie">
            <div className={ds.type}>
              {TYPE_SCALE.map((token) => (
                <div key={token} className={ds.typeRow}>
                  <code>{token}</code>
                  <span style={{ fontSize: `var(${token})` }}>Équité 1 234,56</span>
                </div>
              ))}
              <p className={s.note}>
                IBM Plex Sans pour le texte, IBM Plex Mono pour les identifiants ; chiffres tabulaires
                partout.
              </p>
            </div>
          </Panel>
          <Panel title="Chiffres">
            <div className={ds.figures}>
              <Amount value="12.40" signed unit="USD" />
              <Amount value="-8.15" signed unit="USD" />
              <Amount value="0.00" signed unit="USD" />
              <Percent value="0.0124" signed digits={2} />
              <Exact value="2641.37" />
              <Exact value="1.084725" />
            </div>
            <p className={s.note}>
              Signe toujours affiché, signe moins typographique, décimales de la source conservées.
            </p>
          </Panel>
        </div>

        <div className={s.span6}>
          <Panel title="Chaîne de contrôle">
            <div className={s.stack}>
              {CHAINS.map((c) => (
                <div key={c.label} className={ds.chainRow}>
                  <span className={s.sub}>{c.label}</span>
                  <ControlChain chain={c.chain} />
                </div>
              ))}
            </div>
          </Panel>
        </div>

        <div className={`${s.span6} ${s.stack}`}>
          <Panel title="Étiquettes">
            <div className={ds.row}>
              <OriginBadge origin="SIMULATED" />
              <OriginBadge origin="EXTERNAL_HISTORICAL" />
              <OriginBadge origin="XM_DEMO" />
              <OriginBadge origin="XM_REAL" />
              <UntrustedTag />
            </div>
            <div className={ds.row}>
              <ServiceTag state="ok" />
              <ServiceTag state="degraded" />
              <ServiceTag state="down" />
              <ServiceTag state="pending" />
            </div>
            <div className={ds.row}>
              <SeverityTag severity="INFO" />
              <SeverityTag severity="WARNING" />
              <SeverityTag severity="CRITICAL" />
            </div>
            <div className={ds.row}>
              {(["neutral", "accent", "good", "warning", "critical", "muted"] as const).map((tone) => (
                <Tag key={tone} tone={tone}>
                  {tone}
                </Tag>
              ))}
            </div>
            <div className={ds.row}>
              <TraderTag trader="trader-a" />
              <TraderTag trader="trader-b" />
              <TraderTag trader="trader-c" />
            </div>
          </Panel>
          <Panel title="Commandes et jauges">
            <div className={s.stack}>
              <div className={ds.row}>
                <Button className={panelStyles.button}>Bouton</Button>
                <PendingAction
                  label="Signer"
                  milestone="4.7"
                  icon={<FileSignature size={14} aria-hidden="true" />}
                />
              </div>
              <Meter label="Jauge normale" fraction={0.42} valueText="42 %" />
              <Meter label="Jauge d'alerte" fraction={0.78} valueText="78 %" />
              <Meter label="Jauge critique" fraction={0.95} valueText="95 %" />
            </div>
          </Panel>
          <Panel title="État vide">
            <EmptyState title="Aucune position ouverte pour ces filtres.">
              Les positions apparaîtront ici dès leur ouverture.
            </EmptyState>
          </Panel>
        </div>
      </div>
    </>
  );
}
