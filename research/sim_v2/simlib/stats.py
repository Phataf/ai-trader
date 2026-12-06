"""Statistiques par trade, corrections pour tests multiples, tailles d'échantillon et Kelly.

Choix méthodologiques (détaillés dans le README) :
- test unilatéral H1 : gain net moyen > 0, statistique t de Student, approximation normale (n >= 100) ;
- correction de Holm sur les dix configurations testées (contrôle du risque d'au moins une fausse découverte) ;
- ratio de Sharpe dégonflé (Bailey et López de Prado, 2014) pour la meilleure configuration retenue parmi N essais ;
- taille d'échantillon n = ((z(1-alpha) + z(puissance)) * sigma / delta)^2, test unilatéral.
"""

from __future__ import annotations

import math
from statistics import NormalDist

import numpy as np
import pandas as pd

N01 = NormalDist()
EULER_GAMMA = 0.5772156649


def one_sided_p(mean: float, sd: float, n: int) -> tuple[float, float]:
    t = mean / (sd / math.sqrt(n)) if sd > 0 and n > 1 else float("nan")
    return t, 1.0 - N01.cdf(t)


def holm(pvals: pd.Series) -> pd.Series:
    order = pvals.sort_values()
    m = len(order)
    adj, running = {}, 0.0
    for i, (k, p) in enumerate(order.items()):
        running = max(running, min(1.0, (m - i) * p))
        adj[k] = running
    return pd.Series(adj).reindex(pvals.index)


def kelly_empirical(r: np.ndarray) -> float:
    """Fraction de risque par trade qui maximise la croissance logarithmique sur la distribution observée."""
    if r.mean() <= 0:
        return 0.0
    lo = -1.0 / r.min() if r.min() < 0 else 1.0
    grid = np.linspace(0, min(0.99 * lo, 1.0), 2001)[1:]
    g = np.array([np.mean(np.log1p(f * r)) for f in grid])
    return float(grid[int(np.argmax(g))]) if g.max() > 0 else 0.0


def sample_size(sigma: float, delta: float, alpha: float, power: float) -> int:
    z = N01.inv_cdf(1 - alpha) + N01.inv_cdf(power)
    return int(math.ceil((z * sigma / delta) ** 2))


def deflated_sharpe(sr_hat: float, n_obs: int, skew: float, kurt: float, sr_trials: np.ndarray) -> dict:
    """Probabilité que le vrai ratio de Sharpe dépasse celui qu'on attendrait du meilleur de N essais sans avantage."""
    n_trials = len(sr_trials)
    var_sr = float(np.var(sr_trials, ddof=1))
    sr0 = math.sqrt(var_sr) * (
        (1 - EULER_GAMMA) * N01.inv_cdf(1 - 1 / n_trials) + EULER_GAMMA * N01.inv_cdf(1 - 1 / (n_trials * math.e))
    )
    denom = math.sqrt(max(1e-12, 1 - skew * sr_hat + (kurt - 1) / 4 * sr_hat**2))
    z = (sr_hat - sr0) * math.sqrt(n_obs - 1) / denom
    return {"sr_hat": sr_hat, "sr0_expected_max": sr0, "dsr_probability": N01.cdf(z), "n_trials": n_trials}


def losing_streak(r: np.ndarray, weeks: np.ndarray) -> tuple[int, int]:
    best, cur, start, best_span = 0, 0, 0, (0, 0)
    for i, x in enumerate(r):
        if x < 0:
            cur += 1
            if cur == 1:
                start = i
            if cur > best:
                best, best_span = cur, (start, i)
        else:
            cur = 0
    n_weeks = len(set(weeks[best_span[0] : best_span[1] + 1])) if best else 0
    return best, n_weeks


def per_trade_table(tr: pd.DataFrame, params: dict, n_weeks: float) -> pd.DataFrame:
    rows = []
    for c in params["configurations"]:
        t = tr[tr.config == c["id"]].sort_values("entry_time")
        r = t.R.to_numpy()
        sd = float(r.std(ddof=1))
        tstat, p = one_sided_p(float(r.mean()), sd, len(r))
        rows.append(
            {
                "config": c["id"],
                "symbol": c["symbol"],
                "strategy": c["strategy"],
                "n_trades": len(r),
                "trades_per_week": len(r) / n_weeks,
                "win_rate_pct": float((r > 0).mean() * 100),
                "mean_gross_R": float(t.gross_R.mean()),
                "mean_net_R": float(r.mean()),
                "sd_R": sd,
                "mean_cost_R": float(t.cost_R.mean()),
                "t_net": tstat,
                "p_one_sided": p,
                "kelly_pct": kelly_empirical(r) * 100,
                "skew": float(pd.Series(r).skew()),
                "kurtosis": float(pd.Series(r).kurt() + 3),
            }
        )
    out = pd.DataFrame(rows).set_index("config")
    out["p_holm"] = holm(out.p_one_sided)
    return out.reset_index()
