"""Construit results/SUMMARY.md à partir des fichiers CSV de results/ (aucun calcul nouveau)."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
RES = HERE / "results"
HZ = {"1_semaine": "1 semaine", "2_semaines": "2 semaines", "1_mois": "1 mois", "2_mois": "2 mois", "3_mois": "3 mois"}


def pct(x: float) -> str:
    return "—" if pd.isna(x) else f"{x:.1f}".replace(".", ",").replace("-", "−") + " %"


def num(x: float, d: int = 0) -> str:
    if pd.isna(x):
        return "—"
    return f"{x:,.{d}f}".replace(",", " ").replace(".", ",").replace("-", "−")


def table(df: pd.DataFrame) -> str:
    lines = ["| " + " | ".join(df.columns) + " |", "| " + " | ".join("---" for _ in df.columns) + " |"]
    lines += ["| " + " | ".join(str(v) for v in row) + " |" for row in df.itertuples(index=False)]
    return "\n".join(lines)


def main() -> None:
    h = pd.read_csv(RES / "horizons.csv")
    out = [
        "# Résultats sim_v3 — horizons de 1 semaine à 3 mois",
        "",
        "Données : historique externe (export MT5 d'un courtier tiers, 2 janvier 2025 au 15 mai 2026), pas XM. "
        "Stratégies non validées : ces probabilités décrivent l'historique, pas l'avenir. "
        "« Atteint » = touché au moins une fois pendant la période ; « fin » = niveau de fin de période, positions "
        "ouvertes valorisées. Perte quasi totale = capital à 10 % du départ ou moins. Délai : jours de trading, "
        "médiane parmi les trajectoires qui atteignent l'objectif.",
        "",
    ]
    main_m = "blocs_10j"
    for cid in ["XAU-ORB", "XAU-ORB-RND", "XAU-TREND", "XAU-TREND-W", "XAU-TREND-RND"]:
        x = h[(h.config == cid) & (h.method == main_m) & h.risk_pct.isin([2.0, 5.0, 10.0, 20.0, 33.0])]
        rows = []
        for r in x.itertuples():
            rows.append(
                {
                    "Risque": pct(r.risk_pct),
                    "Horizon": HZ[r.horizon],
                    "+50 % atteint": pct(r.p_touch_50),
                    "+50 % en fin": pct(r.p_end_50),
                    "+100 % atteint": pct(r.p_touch_100),
                    "+100 % en fin": pct(r.p_end_100),
                    "+200 % en fin": pct(r.p_end_200),
                    "Délai +100 %": num(r.median_days_to_100),
                    "Fin en perte": pct(r.p_end_loss),
                    "Fin sous −50 %": pct(r.p_end_below_half),
                    "Perte quasi totale": pct(r.p_quasi_total_loss),
                    "Rendement médian": pct(r.median_return_pct),
                    "Rendement moyen": pct(r.mean_return_pct),
                    "Repli maximal médian": pct(r.median_max_drawdown_pct),
                }
            )
        out += [f"## {cid} — bootstrap par blocs de 10 jours, 10 000 trajectoires", "", table(pd.DataFrame(rows)), ""]
    x = h[
        (h.method == "historique")
        & h.config.isin(["XAU-ORB", "XAU-ORB-RND"])
        & h.risk_pct.isin([2.0, 5.0, 10.0])
        & h.horizon.isin(["1_mois", "3_mois"])
    ]
    rows = [
        {
            "Stratégie": r.config,
            "Risque": pct(r.risk_pct),
            "Horizon": HZ[r.horizon],
            "Fenêtres": r.n_paths,
            "+100 % atteint": pct(r.p_touch_100),
            "+100 % en fin": pct(r.p_end_100),
            "Fin en perte": pct(r.p_end_loss),
            "Rendement médian": pct(r.median_return_pct),
        }
        for r in x.itertuples()
    ]
    out += [
        "## Trajectoires historiques continues (fenêtres glissantes, très chevauchantes)",
        "",
        table(pd.DataFrame(rows)),
        "",
    ]
    s = pd.read_csv(RES / "dependence_sensitivity.csv")
    s = s[(s.config == "XAU-ORB")]
    rows = [
        {
            "Blocs (jours)": r.mean_block_days,
            "Risque": pct(r.risk_pct),
            "Horizon": HZ[r.horizon],
            "+100 % en fin": pct(r.p_end_100),
            "Fin en perte": pct(r.p_end_loss),
            "Perte quasi totale": pct(r.p_quasi_total_loss),
            "Rendement moyen": pct(r.mean_return_pct),
        }
        for r in s.itertuples()
    ]
    out += [
        "## Sensibilité à la dépendance temporelle (XAU-ORB ; 1 = jours indépendants)",
        "",
        table(pd.DataFrame(rows)),
        "",
    ]
    p = pd.read_csv(RES / "profit_policies.csv")
    p = p[p.horizon == "3_mois"]
    rows = [
        {
            "Stratégie": r.config,
            "Risque": pct(r.risk_pct),
            "Politique": r.policy,
            "+100 % en fin": pct(r.p_end_100),
            "Fin en perte": pct(r.p_end_loss),
            "Fin sous −50 %": pct(r.p_end_below_half),
            "Rendement médian": pct(r.median_return_pct),
            "Rendement moyen": pct(r.mean_return_pct),
        }
        for r in p.itertuples()
    ]
    out += ["## Gestion des bénéfices après +100 %, sur 3 mois", "", table(pd.DataFrame(rows)), ""]
    y = pd.read_csv(RES / "year_cycles.csv")
    rows = [
        {
            "Stratégie": r.config,
            "Risque": pct(r.risk_pct),
            "Cycle": r.cycle,
            "Résultat net médian": num(r.median_net_usd) + " USD",
            "Résultat net moyen": num(r.mean_net_usd) + " USD",
            "Net positif": pct(r.p_net_positive),
            "Apports médians": num(r.median_deposits_usd) + " USD",
            "Perte quasi totale au moins une fois": pct(r.p_quasi_total_loss_once),
            "Couvre le budget Lancement": pct(r.p_net_covers_Lancement),
        }
        for r in y.itertuples()
    ]
    out += ["## Un an de trading : cycles financiers, apports et frais du projet", "", table(pd.DataFrame(rows)), ""]
    st = pd.read_csv(RES / "per_trade_stats_v3.csv")
    rows = [
        {
            "Configuration": r.config,
            "Trades": r.n_trades,
            "Détention moyenne (jours)": num(r.mean_hold_days, 1),
            "Gain brut": num(r.mean_gross_R, 2) + " R",
            "Swaps": num(r.mean_swap_R, 2) + " R",
            "Gain net": num(r.mean_net_R, 2) + " R",
            "p unilatérale": num(r.p_one_sided, 2),
            "p Holm (17 essais)": num(r.p_holm_17, 2),
        }
        for r in st.itertuples()
    ]
    out += ["## Suivi de tendance, statistiques par trade", "", table(pd.DataFrame(rows)), ""]
    b = pd.read_csv(RES / "breakeven_capital.csv")
    rows = [
        {
            "Stratégie": r.config,
            "Risque": pct(r.risk_pct),
            "Rendement mensuel moyen": pct(r.mean_monthly_return_pct),
            "Rendement mensuel médian": pct(r.median_monthly_return_pct),
            "Capital couvrant 95 USD par mois (moyenne)": num(r.breakeven_capital_mean_Lancement_usd) + " USD",
        }
        for r in b.itertuples()
    ]
    out += ["## Capital de rentabilité (sur la moyenne, avantage non démontré)", "", table(pd.DataFrame(rows)), ""]
    (RES / "SUMMARY.md").write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"{RES / 'SUMMARY.md'} écrit")


if __name__ == "__main__":
    main()
