import { type Density, type PnlPalette, type ThemePref, usePreferences } from "@/app/preferences";
import { Amount, Percent } from "@/components/Figures";
import { KeyValues, PageHeader, Panel, Segmented } from "@/components/Panel";
import { useDataSource } from "@/data/hooks";
import { useEnvironment } from "@/data/useEnvironment";
import { useI18n } from "@/i18n";
import s from "./screens.module.css";
import st from "./settings.module.css";

const SHORTCUTS: { keys: string[]; action: string }[] = [
  { keys: ["Ctrl", "K"], action: "Ouvrir la palette de commandes (écrans et décisions)" },
  { keys: ["Tab"], action: "Passer à l'élément suivant ; le premier arrêt mène au contenu principal" },
  { keys: ["Entrée"], action: "Ouvrir la ligne sélectionnée d'un tableau" },
  { keys: ["←", "→"], action: "Changer d'onglet ou de segment" },
  { keys: ["Échap"], action: "Fermer la palette ou le menu mobile" },
];

export function SettingsScreen() {
  const { m } = useI18n();
  const prefs = usePreferences();
  const { info } = useDataSource();
  const environment = useEnvironment();
  return (
    <>
      <PageHeader title={m.prefs.title} />
      <div className={s.grid}>
        <div className={s.span7}>
          <Panel title="Affichage">
            <div className={st.rows}>
              <div className={st.row}>
                <span className={st.label} id="pref-theme">
                  {m.prefs.theme}
                </span>
                <Segmented<ThemePref>
                  label={m.prefs.theme}
                  value={prefs.theme}
                  onChange={(v) => prefs.set("theme", v)}
                  options={[
                    { id: "system", label: m.prefs.themeSystem },
                    { id: "dark", label: m.prefs.themeDark },
                    { id: "light", label: m.prefs.themeLight },
                  ]}
                />
              </div>
              <div className={st.row}>
                <span className={st.label}>{m.prefs.density}</span>
                <Segmented<Density>
                  label={m.prefs.density}
                  value={prefs.density}
                  onChange={(v) => prefs.set("density", v)}
                  options={[
                    { id: "comfortable", label: m.prefs.comfortable },
                    { id: "compact", label: m.prefs.compact },
                  ]}
                />
              </div>
              <div className={st.row}>
                <span className={st.label}>{m.prefs.pnl}</span>
                <Segmented<PnlPalette>
                  label={m.prefs.pnl}
                  value={prefs.pnl}
                  onChange={(v) => prefs.set("pnl", v)}
                  options={[
                    { id: "classic", label: m.prefs.pnlClassic },
                    { id: "accessible", label: m.prefs.pnlAccessible },
                  ]}
                />
                <span className={st.preview}>
                  <span className="visually-hidden">Aperçu : </span>
                  <Amount value="12.40" signed unit="USD" />
                  <Amount value="-8.15" signed unit="USD" />
                  <Percent value="0.0124" signed digits={2} />
                </span>
                <p className={s.note}>{m.prefs.pnlHint}</p>
              </div>
            </div>
            <p className={`${s.note} ${st.stored}`}>{m.prefs.stored}</p>
          </Panel>
        </div>
        <div className={`${s.span5} ${s.stack}`}>
          <Panel title="Source des données">
            <KeyValues
              items={[
                { label: m.env.label, value: m.env[environment] },
                {
                  label: "Nature",
                  value: info.mock ? "Maquette, données fictives (SIMULATED)" : "API locale de lecture",
                },
                {
                  label: m.mock.frozenClock,
                  value: info.frozenAt ? <span className="num">{info.frozenAt}</span> : "—",
                },
                { label: "Accès", value: "Lecture seule : aucun ordre, aucune limite, aucun secret" },
              ]}
            />
          </Panel>
          <Panel title="Raccourcis clavier">
            <dl className={st.shortcuts}>
              {SHORTCUTS.map((sc) => (
                <div key={sc.action} className={st.shortcut}>
                  <dt>
                    {sc.keys.map((k) => (
                      <kbd key={k}>{k}</kbd>
                    ))}
                  </dt>
                  <dd>{sc.action}</dd>
                </div>
              ))}
            </dl>
          </Panel>
        </div>
      </div>
    </>
  );
}
