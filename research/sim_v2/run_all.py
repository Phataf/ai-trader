"""Reproduit toutes les simulations du cadrage (révision 3) et écrit les résultats dans results/.

Usage :
    python fetch_data.py --data-dir data          # vérifie une copie locale (source abandonnée, aucun téléchargement)
    python run_all.py --data-dir data              # environ 5 à 10 minutes sur un portable récent

Tous les tirages aléatoires utilisent des graines fixes (params.yaml) : deux exécutions identiques
produisent les mêmes fichiers de résultats.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from simlib.cycles import simulate_cycles  # noqa: E402
from simlib.engine import load_m1  # noqa: E402
from simlib.stats import deflated_sharpe, losing_streak, per_trade_table, sample_size  # noqa: E402
from simlib.strategies import all_trades  # noqa: E402
from simlib.theory import theory_grid  # noqa: E402
from simlib.weekly import TradeBook, historical_weeks, run_weeks, sample_iid_weeks, summarize, week_key  # noqa: E402


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_data(data_dir: Path) -> dict:
    expected = {}
    for line in (HERE / "CHECKSUMS.sha256").read_text().splitlines():
        if line.strip():
            digest, name = line.split()
            expected[name] = digest
    found = {}
    for name, digest in expected.items():
        p = data_dir / name
        if not p.exists():
            raise SystemExit(f"Fichier manquant : {p}. Lancez d'abord fetch_data.py.")
        found[name] = sha256(p)
        if found[name] != digest:
            raise SystemExit(f"Empreinte inattendue pour {name} : les données ont changé, résultats non comparables.")
    return found


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=str(HERE / "data"))
    ap.add_argument("--out-dir", default=str(HERE / "results"))
    args = ap.parse_args()
    data_dir, out = Path(args.data_dir), Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    params = yaml.safe_load((HERE / "params.yaml").read_text(encoding="utf-8"))
    t0 = time.time()
    checksums = verify_data(data_dir)
    acc = params["account"]
    start = acc["start_capital"]

    # 1. Trades pour chaque facteur de spread
    trades = {}
    for sf in params["costs"]["spread_factors"]:
        trades[sf] = all_trades(data_dir, params, sf)
        print(f"trades spread x{sf}: {len(trades[sf])}", flush=True)
    tr = trades[1.0]
    tr.assign(data_origin=params["data"]["data_origin"]).to_csv(out / "trades_spread_x1.csv.gz", index=False)
    span_weeks = (tr.entry_time.max() - tr.entry_time.min()).days / 7

    # 2. Statistiques par trade, dix configurations, et sensibilité aux spreads
    pt = per_trade_table(tr, params, span_weeks)
    pt.to_csv(out / "per_trade_stats.csv", index=False)
    sens_rows = []
    for sf, t in trades.items():
        for c in params["configurations"]:
            r = t[t.config == c["id"]].R
            sens_rows.append({"spread_factor": sf, "config": c["id"], "n_trades": len(r), "mean_net_R": r.mean()})
    pd.DataFrame(sens_rows).to_csv(out / "spread_sensitivity_per_trade.csv", index=False)

    # 3. Cycles hebdomadaires : dix configurations, grille de risque, trois politiques, deux méthodes
    books = {c["id"]: TradeBook(tr[tr.config == c["id"]], params) for c in params["configurations"]}
    weekly_rows = []
    iid_samples = {}
    for k, c in enumerate(params["configurations"]):
        book = books[c["id"]]
        rng = np.random.default_rng(params["bootstrap"]["seed"] + k)
        iid_samples[c["id"]] = sample_iid_weeks(book, params["bootstrap"]["weeks"], rng)
        hist = historical_weeks(book)
        for f in params["risk_grid"]:
            for pol in params["policies"]:
                for method, idx in (("trades", iid_samples[c["id"]]), ("semaines", hist)):
                    s = summarize(run_weeks(book, idx, f, pol, start))
                    weekly_rows.append(
                        {
                            "config": c["id"],
                            "risk_pct": int(round(f * 100)),
                            "policy": pol,
                            "method": method,
                            "n_weeks": idx.shape[0],
                            **s,
                        }
                    )
    weekly = pd.DataFrame(weekly_rows)
    weekly.to_csv(out / "weekly_cycles.csv", index=False)

    # 4. Sensibilité de la probabilité de doubler aux spreads (configuration de référence, mandat M4)
    ref = params["focus"]["sensitivity"]
    sym_ref = next(c for c in params["configurations"] if c["id"] == ref)
    sens_week = []
    for sf, t in trades.items():
        book = TradeBook(t[t.config == ref], params)
        idx = sample_iid_weeks(book, params["bootstrap"]["weeks"], np.random.default_rng(params["bootstrap"]["seed"]))
        for name, f in params["mandates"].items():
            s = summarize(run_weeks(book, idx, f, "stop200", start))
            sens_week.append(
                {
                    "spread_factor": sf,
                    "config": ref,
                    "mandate": name,
                    "risk_pct": int(round(f * 100)),
                    "p_touch_100": s["p_touch_100"],
                    "p_loss_gt_50": s["p_loss_gt_50"],
                }
            )
    pd.DataFrame(sens_week).to_csv(out / "spread_sensitivity_weekly.csv", index=False)

    # 5. Modèles de cycle sur 52 semaines
    cyc_rows = []
    for k, cid in enumerate(params["focus"]["cycles"]):
        for f in params["cycles"]["risk_levels"]:
            r = simulate_cycles(books[cid], f, params, params["cycles"]["seed"] + k)
            cyc_rows.append({"config": cid, "risk_pct": int(round(f * 100)), **r})
    pd.DataFrame(cyc_rows).to_csv(out / "cycles_52_weeks.csv", index=False)

    # 6. Mois (4 semaines) et trimestres (13 semaines) à capital fixe, arrêt à +100 %
    mq_rows = []
    for cid in params["focus"]["cycles"]:
        book = books[cid]
        for name, f in params["mandates"].items():
            res = run_weeks(book, iid_samples[cid], f, "stop200", start)
            pnl = res["eq"] - start
            row = {
                "config": cid,
                "mandate": name,
                "risk_pct": int(round(f * 100)),
                "week_mean": pnl.mean(),
                "week_median": float(np.median(pnl)),
            }
            for h in (4, 13):
                m = pnl[: (len(pnl) // h) * h].reshape(-1, h).sum(axis=1)
                row[f"{h}w_mean"] = m.mean()
                row[f"{h}w_median"] = float(np.median(m))
                row[f"{h}w_p_positive"] = float((m > 0).mean() * 100)
            row["month_mean_4_33w"] = pnl.mean() * 52 / 12
            mq_rows.append(row)
    pd.DataFrame(mq_rows).to_csv(out / "fixed_capital_months_quarters.csv", index=False)

    # 7. Monte-Carlo paramétrique
    theory_grid(params).to_csv(out / "theory_grid.csv", index=False)

    # 8. Tailles d'échantillon
    st = params["stats"]
    ss_rows = []
    for alpha, label in ((st["alpha_gate"], "porte statistique"), (st["alpha_comparison"], "comparaison d'approches")):
        for sigma in st["dispersions_R"]:
            for delta in st["effect_sizes_R"]:
                ss_rows.append(
                    {
                        "usage": label,
                        "alpha_one_sided": alpha,
                        "power": st["power"],
                        "sigma_R": sigma,
                        "delta_R": delta,
                        "n_trades": max(st["min_trades_floor"], sample_size(sigma, delta, alpha, st["power"])),
                        "n_trades_formula": sample_size(sigma, delta, alpha, st["power"]),
                    }
                )
    pd.DataFrame(ss_rows).to_csv(out / "sample_sizes.csv", index=False)

    # 9. Régimes de volatilité et sous-périodes (configuration de référence)
    t_ref = tr[tr.config == ref].sort_values("entry_time").copy()
    m1 = load_m1(data_dir, sym_ref["symbol"], params["data"]["server_time_offset_vs_new_york_hours"])
    daily = m1.close.resample("1D").last().dropna()
    vol = np.log(daily).diff().rolling(20).std().shift(1)  # connue avant la séance
    t_ref["day"] = t_ref.entry_time.dt.floor("1D")
    t_ref["vol"] = vol.reindex(pd.DatetimeIndex(t_ref.day)).to_numpy()
    t_ref["period"] = np.where(
        t_ref.entry_time < pd.Timestamp("2025-07-01", tz="UTC"),
        "2025-S1",
        np.where(t_ref.entry_time < pd.Timestamp("2026-01-01", tz="UTC"), "2025-S2", "2026"),
    )
    t_vol = t_ref.dropna(subset=["vol"]).copy()  # les 20 premières séances n'ont pas d'historique de volatilité
    t_vol["regime"] = pd.qcut(t_vol.vol, 3, labels=["calme", "moyen", "agite"])
    reg = (
        pd.concat(
            [
                t_vol.groupby("regime", observed=True).R.agg(["count", "mean"]).assign(kind="regime_volatilite"),
                t_ref.groupby("period").R.agg(["count", "mean"]).assign(kind="sous_periode"),
            ]
        )
        .reset_index()
        .rename(columns={"index": "group", "count": "n_trades", "mean": "mean_net_R"})
    )
    reg.to_csv(out / "regimes_periods.csv", index=False)

    # 10. Séries de pertes et Sharpe dégonflé
    streak_rows = []
    for c in params["configurations"]:
        t = tr[tr.config == c["id"]].sort_values("entry_time")
        n, w = losing_streak(t.R.to_numpy(), t.entry_time.apply(week_key).to_numpy())
        streak_rows.append({"config": c["id"], "max_losing_streak": n, "weeks_spanned": w})
    pd.DataFrame(streak_rows).to_csv(out / "losing_streaks.csv", index=False)
    srs = (pt.mean_net_R / pt.sd_R).to_numpy()
    best = pt.loc[pt.mean_net_R.idxmax()]
    dsr = deflated_sharpe(
        float(best["mean_net_R"] / best["sd_R"]),
        int(best["n_trades"]),
        float(best["skew"]),
        float(best["kurtosis"]),
        srs,
    )
    dsr["config"] = best["config"]

    # 11. Synthèse et informations d'exécution
    def wk(cid, f, pol, method="trades"):
        r = weekly[
            (weekly.config == cid)
            & (weekly.risk_pct == int(round(f * 100)))
            & (weekly.policy == pol)
            & (weekly.method == method)
        ]
        return r.iloc[0].to_dict()

    summary = {
        "data_origin": params["data"]["data_origin"],
        "span_weeks": span_weeks,
        "deflated_sharpe_best": dsr,
        "mandates": {
            name: {
                "risk": f,
                "stop200": wk(ref, f, "stop200"),
                "stop300": wk(ref, f, "stop300"),
                "random_stop200": wk("XAU-ORB-RND", f, "stop200"),
                "historical_stop200": wk(ref, f, "stop200", "semaines"),
            }
            for name, f in params["mandates"].items()
        },
    }
    (out / "summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False, default=float), encoding="utf-8"
    )
    info = {
        "python": sys.version,
        "platform": platform.platform(),
        "numpy": np.__version__,
        "pandas": pd.__version__,
        "data_checksums": checksums,
        "params_sha256": sha256(HERE / "params.yaml"),
        "runtime_seconds": round(time.time() - t0, 1),
    }
    (out / "run_info.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    print(f"terminé en {info['runtime_seconds']} s", flush=True)


if __name__ == "__main__":
    main()
