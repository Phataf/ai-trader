"""Simulations multi-horizons du cadrage (sim_v3) : de 1 semaine à 3 mois, sans échéance imposée au trading.

Complète sim_v2 sans en modifier les résultats : mêmes données (historique externe), mêmes coûts, mêmes règles de
compte et mêmes stratégies intrajournalières, plus une famille de suivi de tendance tenue sur plusieurs jours.

Usage, depuis ce dossier :
    python ../sim_v2/fetch_data.py --data-dir ../sim_v2/data     # vérifie une copie locale ; aucun téléchargement
    python run_all.py --data-dir ../sim_v2/data                   # quelques minutes ; écrit results/

Graines fixes (params.yaml) : deux exécutions donnent les mêmes résultats.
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
sys.path.insert(0, str(HERE.parent / "sim_v2"))

from simlib.engine import Market  # noqa: E402
from simlib.stats import holm, one_sided_p  # noqa: E402
from simlib.strategies import all_trades  # noqa: E402
from simlib3.paths import (  # noqa: E402
    Book,
    DailySeries,
    historical_paths,
    horizon_metrics,
    simulate,
    simulate_daily,
    stationary_bootstrap,
    year_with_cycles,
)
from simlib3.trend import server_time, trend_trades  # noqa: E402

ORIGIN = "EXTERNAL_HISTORICAL"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_data(data_dir: Path) -> dict:
    found = {}
    for line in (HERE / "CHECKSUMS.sha256").read_text().splitlines():
        if not line.strip():
            continue
        digest, name = line.split()
        p = data_dir / name
        if not p.exists():
            raise SystemExit(f"Fichier manquant : {p}. Lancez d'abord ../sim_v2/fetch_data.py.")
        found[name] = sha256(p)
        if found[name] != digest:
            raise SystemExit(f"Empreinte inattendue pour {name} : résultats non comparables.")
    return found


def server_days(t: pd.Series, offset: int) -> pd.Series:
    return pd.Series(server_time(pd.DatetimeIndex(t), offset).normalize(), index=t.index)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=str(HERE.parent / "sim_v2" / "data"))
    ap.add_argument("--out-dir", default=str(HERE / "results"))
    args = ap.parse_args()
    data_dir, out = Path(args.data_dir), Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    p3 = yaml.safe_load((HERE / "params.yaml").read_text(encoding="utf-8"))
    base = yaml.safe_load((HERE / p3["base_params"]).read_text(encoding="utf-8"))
    acc = base["account"]
    off = p3["calendar"]["server_offset_vs_new_york_hours"]
    t0 = time.time()
    checksums = verify_data(data_dir)

    # 1. Trades : stratégies intrajournalières de sim_v2 (spread x1) et suivi de tendance
    intra = all_trades(data_dir, base, 1.0)
    intra["hold_days"] = 0
    intra["mtm"] = [[r] for r in intra.R]
    intra["variant"] = "intraday"
    specs = pd.read_csv(data_dir / "symbol_specs.csv").set_index("name")
    pt = p3["trend"]
    rows = []
    calendar = set()
    for sym, short in pt["symbols"].items():
        mkt = Market(data_dir, sym, base, 1.0)
        calendar |= set(server_time(mkt.t, off).normalize())
        runs = [("base", 1.0, f"{short}-TREND"), ("random", 1.0, f"{short}-TREND-RND")]
        if short == "XAU":
            runs += [("weekly", 1.0, "XAU-TREND-W"), ("base", 0.0, "XAU-TREND-SANS-SWAP")]
        for variant, sm, cid in runs:
            for r in trend_trades(mkt, specs.loc[sym], pt, off, variant, sm):
                r["config"] = cid
                rows.append(r)
        print(f"{sym} : {time.time() - t0:.0f} s", flush=True)
    trend = pd.DataFrame(rows)
    cal = sorted(d for d in calendar if d.weekday() < 5)
    day_index = {d: i for i, d in enumerate(cal)}
    n_days = len(cal)
    tr = pd.concat([intra, trend], ignore_index=True)
    tr["entry_day"] = server_days(tr.entry_time, off).map(day_index)
    tr["exit_day"] = server_days(tr.exit_time, off).map(day_index)
    if tr.entry_day.isna().any():
        raise SystemExit("jour d'entrée hors calendrier")
    tr["entry_day"] = tr.entry_day.astype(int)
    tr["data_origin"] = ORIGIN
    trend.drop(columns=["mtm"]).assign(data_origin=ORIGIN).to_csv(
        out / "trend_trades.csv.gz", index=False, compression={"method": "gzip", "mtime": 0}
    )
    span_weeks = n_days / 5

    # 2. Statistiques par trade : sept nouvelles configurations ; Holm sur les dix-sept configurations testées
    v2 = pd.read_csv(HERE.parent / "sim_v2" / "results" / "per_trade_stats.csv").set_index("config")
    new_ids = ["XAU-TREND", "XAU-TREND-RND", "XAU-TREND-W", "EUR-TREND", "EUR-TREND-RND", "SPX-TREND", "SPX-TREND-RND"]
    stats = []
    for cid in [*new_ids, "XAU-TREND-SANS-SWAP"]:
        g = tr[tr.config == cid]
        tt, pv = one_sided_p(g.R.mean(), g.R.std(ddof=1), len(g))
        stats.append(
            {
                "config": cid,
                "n_trades": len(g),
                "trades_per_week": len(g) / span_weeks,
                "mean_gross_R": g.gross_R.mean(),
                "mean_swap_R": g.swap_R.mean(),
                "mean_net_R": g.R.mean(),
                "sd_net_R": g.R.std(ddof=1),
                "win_rate_pct": (g.R > 0).mean() * 100,
                "mean_hold_days": g.hold_days.mean(),
                "max_hold_days": int(g.hold_days.max()),
                "t_net": tt,
                "p_one_sided": pv,
            }
        )
    st = pd.DataFrame(stats).set_index("config")
    pool = pd.concat([v2.p_one_sided, st.loc[new_ids, "p_one_sided"]])
    st["p_holm_17"] = holm(pool).reindex(st.index)
    st.loc["XAU-TREND-SANS-SWAP", "p_holm_17"] = np.nan  # sensibilité, pas un essai supplémentaire
    st.assign(data_origin=ORIGIN).to_csv(out / "per_trade_stats_v3.csv")

    # 3. Horizons : bootstrap par blocs (L = 10 jours) et trajectoires historiques continues
    books: dict = {cid: Book(tr[tr.config == cid], n_days, acc) for cid in p3["strategies_intraday"]}
    books |= {cid: DailySeries(tr[tr.config == cid], n_days, acc) for cid in new_ids}

    def run(cid: str, D: np.ndarray, f: float, policy: str = "proportionnel", pp: dict | None = None) -> dict:
        bk = books[cid]
        if isinstance(bk, DailySeries):
            return simulate_daily(bk, D, f, policy, pp)
        return simulate(bk, D, f, policy, pp)

    hz = p3["horizons_days"]
    hmax = max(hz.values())
    th = p3["thresholds"]
    bs = p3["bootstrap"]
    costs = p3["project_costs_usd_per_month"]
    dpm = p3["calendar"]["trading_days_per_month"]
    rng = np.random.default_rng(bs["seed"])
    D = stationary_bootstrap(n_days, bs["paths"], hmax, bs["mean_block_days"], rng)
    res = []
    for cid in books:
        for f in p3["risk_grid"]:
            sim = run(cid, D, f)
            for hname, h in hz.items():
                m = horizon_metrics(sim["total"], h, th, monthly_costs=costs, days_per_month=dpm)
                res.append(
                    {
                        "config": cid,
                        "method": f"blocs_{bs['mean_block_days']}j",
                        "horizon": hname,
                        "days": h,
                        "risk_pct": f * 100,
                        **m,
                    }
                )
            for hname, h in hz.items():
                Dh = historical_paths(n_days, h)
                m = horizon_metrics(run(cid, Dh, f)["total"], h, th, monthly_costs=costs, days_per_month=dpm)
                res.append(
                    {"config": cid, "method": "historique", "horizon": hname, "days": h, "risk_pct": f * 100, **m}
                )
        print(f"horizons {cid} : {time.time() - t0:.0f} s", flush=True)
    pd.DataFrame(res).assign(data_origin=ORIGIN).to_csv(out / "horizons.csv", index=False)

    # 4. Sensibilité à la dépendance temporelle : longueur moyenne des blocs (1 = jours indépendants)
    sens = []
    for L in bs["sensitivity_block_days"]:
        DL = stationary_bootstrap(n_days, bs["paths"], hmax, L, np.random.default_rng(bs["seed"] + L))
        for cid in ["XAU-ORB", "XAU-ORB-RND", "XAU-TREND"]:
            for f in [0.05, 0.10, 0.20]:
                sim = run(cid, DL, f)
                for hname in ["1_mois", "3_mois"]:
                    m = horizon_metrics(sim["total"], hz[hname], th)
                    sens.append({"config": cid, "mean_block_days": L, "horizon": hname, "risk_pct": f * 100, **m})
    pd.DataFrame(sens).assign(data_origin=ORIGIN).to_csv(out / "dependence_sensitivity.csv", index=False)

    # 5. Gestion des bénéfices après +100 %
    pp = p3["profit_policies"]
    pol = []
    for cid in ["XAU-ORB", "XAU-ORB-RND", "XAU-TREND"]:
        for f in pp["risk_levels"]:
            for name in ["proportionnel", "plafonné", "sécurisation", "arrêt", "réduction"]:
                sim = run(cid, D, f, policy=name, pp=pp)
                for hname in ["1_mois", "3_mois"]:
                    m = horizon_metrics(sim["total"], hz[hname], th)
                    pol.append({"config": cid, "risk_pct": f * 100, "policy": name, "horizon": hname, **m})
    pd.DataFrame(pol).assign(data_origin=ORIGIN).to_csv(out / "profit_policies.csv", index=False)

    # 6. Un an : cycles financiers de durées différentes, apports, retraits, résultat net et frais du projet
    py = p3["year"]
    DY = stationary_bootstrap(n_days, py["paths"], py["days"], bs["mean_block_days"], np.random.default_rng(py["seed"]))
    yrows = []
    modes = {
        "continu": (None, "proportionnel"),
        "continu_plafonné": (None, "plafonné"),
        **{k: (v, "proportionnel") for k, v in py["cycle_lengths_days"].items()},
    }
    for cid in ["XAU-ORB", "XAU-ORB-RND", "EUR-MOM"]:
        for f in py["risk_levels"]:
            for mname, (L, pol_y) in modes.items():
                y = year_with_cycles(books[cid], DY, f, L, policy=pol_y, pp=pp)
                net = y["net"]
                row = {
                    "config": cid,
                    "risk_pct": f * 100,
                    "cycle": mname,
                    "median_net_usd": float(np.median(net)),
                    "mean_net_usd": float(net.mean()),
                    "p_net_positive": float((net > 0).mean() * 100),
                    "median_deposits_usd": float(np.median(y["deposits"])),
                    "mean_deposits_usd": float(y["deposits"].mean()),
                    "median_withdrawals_usd": float(np.median(y["withdrawals"])),
                    "p_quasi_total_loss_once": float(y["ruin"].mean() * 100),
                }
                for cname, c in costs.items():
                    row[f"p_net_covers_{cname}"] = float((net >= 12 * c).mean() * 100)
                    row[f"median_project_result_{cname}"] = float(np.median(net) - 12 * c)
                yrows.append(row)
        print(f"année {cid} : {time.time() - t0:.0f} s", flush=True)
    pd.DataFrame(yrows).assign(data_origin=ORIGIN).to_csv(out / "year_cycles.csv", index=False)

    # 7. Capital de rentabilité : capital pour lequel le gain moyen mensuel couvre les frais du projet
    hdf = pd.DataFrame(res)
    be = []
    for cid in ["XAU-ORB", "XAU-TREND"]:
        for f in [0.02, 0.05, 0.10, 0.20]:
            r = hdf[
                (hdf.config == cid)
                & (hdf.method == f"blocs_{bs['mean_block_days']}j")
                & (hdf.days == dpm)
                & (np.isclose(hdf.risk_pct, f * 100))
            ].iloc[0]
            mean_m, med_m = r.mean_return_pct / 100, r.median_return_pct / 100
            row = {
                "config": cid,
                "risk_pct": f * 100,
                "mean_monthly_return_pct": mean_m * 100,
                "median_monthly_return_pct": med_m * 100,
            }
            for cname, c in costs.items():
                row[f"breakeven_capital_mean_{cname}_usd"] = c / mean_m if mean_m > 0 else float("inf")
                row[f"breakeven_capital_median_{cname}_usd"] = c / med_m if med_m > 0 else float("inf")
            be.append(row)
    pd.DataFrame(be).assign(data_origin=ORIGIN).to_csv(out / "breakeven_capital.csv", index=False)

    info = {
        "data_origin": ORIGIN,
        "checksums": checksums,
        "n_trading_days": n_days,
        "first_day": str(cal[0].date()),
        "last_day": str(cal[-1].date()),
        "seconds": round(time.time() - t0, 1),
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "numpy": np.__version__,
        "pandas": pd.__version__,
    }
    (out / "run_info.json").write_text(json.dumps(info, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(info, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
