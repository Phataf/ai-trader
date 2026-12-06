"""Cycles hebdomadaires de 100 USD, simulés de façon vectorisée.

Deux méthodes :
- « trades » : chaque semaine simulée tire un nombre de trades dans la distribution historique des trades par semaine,
  puis tire ces trades au hasard, avec remise, parmi tous les trades de la configuration (indépendance supposée) ;
- « semaines » : les semaines historiques, rejouées telles quelles (ordre et regroupement réels des trades).
La comparaison des deux mesure l'effet de l'hypothèse d'indépendance.

Règles d'une semaine : risque f du capital courant par trade ; taille plafonnée pour que la marge reste sous
margin_cap_fraction du capital courant, puis arrondie vers le bas au pas de volume ; trade ignoré si la taille
tombe sous le minimum ; capital plancher à 0
(protection contre le solde négatif) ; ruine à ruin_threshold ; arrêt éventuel à +100 % ou +200 %.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

POLICY_TARGET = {"continue": None, "stop200": 2.0, "stop300": 3.0}


def week_key(ts: pd.Timestamp) -> str:
    ny = ts.tz_convert("America/New_York")
    iso = ny.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


class TradeBook:
    """Trades d'une configuration, sous forme de tableaux."""

    def __init__(self, tr: pd.DataFrame, params: dict):
        tr = tr.sort_values("entry_time").reset_index(drop=True)
        self.tr = tr
        sym = tr.sym.iloc[0]
        acc = params["account"]
        self.R = tr.R.to_numpy(float)
        self.risk = tr.risk.to_numpy(float)
        self.entry = tr.entry.to_numpy(float)
        self.min_units = float(acc["min_units"][sym])
        self.lev = float(acc["leverage"][sym])
        self.margin_cap = float(acc["margin_cap_fraction"])
        self.ruin = float(acc["ruin_threshold"])
        weeks = tr.entry_time.apply(week_key)
        self.week_lists = [g.index.to_numpy() for _, g in tr.groupby(weeks, sort=True)]
        self.counts = np.array([len(w) for w in self.week_lists])


def sample_iid_weeks(book: TradeBook, n: int, rng: np.random.Generator) -> np.ndarray:
    """Tableau (n, kmax) d'indices de trades, -1 au-delà du nombre de trades de la semaine."""
    k = rng.choice(book.counts, size=n)
    kmax = int(k.max())
    idx = rng.integers(0, len(book.R), size=(n, kmax))
    idx[np.arange(kmax)[None, :] >= k[:, None]] = -1
    return idx


def historical_weeks(book: TradeBook) -> np.ndarray:
    kmax = int(book.counts.max())
    idx = np.full((len(book.week_lists), kmax), -1, dtype=int)
    for i, w in enumerate(book.week_lists):
        idx[i, : len(w)] = w
    return idx


def run_weeks(book: TradeBook, idx: np.ndarray, f: float, policy: str, eq0: np.ndarray | float) -> dict:
    """Simule des semaines indépendantes ; eq0 = capital de départ (scalaire ou par semaine)."""
    n = idx.shape[0]
    eq = np.full(n, float(eq0)) if np.isscalar(eq0) else np.asarray(eq0, float).copy()
    start = eq.copy()
    hi, peak, mdd = eq.copy(), eq.copy(), np.zeros(n)
    ruined = np.zeros(n, bool)
    stopped = np.zeros(n, bool)
    target = POLICY_TARGET[policy]
    n_trades = np.zeros(n, int)
    for j in range(idx.shape[1]):
        col = idx[:, j]
        valid = col >= 0
        ruined |= valid & (eq <= book.ruin) & ~stopped
        if target is not None:
            stopped |= valid & (eq >= target * start) & ~ruined
        act = valid & ~ruined & ~stopped
        if not act.any():
            continue
        c = np.where(act, col, 0)
        units = f * eq / book.risk[c]
        cap = book.margin_cap * eq * book.lev / book.entry[c]
        units = np.minimum(units, cap)
        # arrondi vers le bas au pas de volume (pas = taille minimale sur un compte Micro)
        units = np.floor(units / book.min_units + 1e-9) * book.min_units
        take = act & (units >= book.min_units)
        pnl = np.where(take, units * book.risk[c] * book.R[c], 0.0)
        eq = np.maximum(eq + pnl, 0.0)
        n_trades += take
        hi = np.maximum(hi, eq)
        peak = np.maximum(peak, eq)
        mdd = np.maximum(mdd, np.where(peak > 0, (peak - eq) / peak, 0.0))
    ruined |= eq <= book.ruin
    return {"eq": eq, "start": start, "hi": hi, "mdd": mdd, "ruined": ruined, "n_trades": n_trades}


def summarize(res: dict) -> dict:
    eq, s, hi = res["eq"], res["start"], res["hi"]
    return {
        "p_touch_100": float((hi >= 2 * s).mean() * 100),
        "p_touch_200": float((hi >= 3 * s).mean() * 100),
        "p_end_100": float((eq >= 2 * s).mean() * 100),
        "p_losing_week": float((eq < s).mean() * 100),
        "p_loss_gt_50": float((eq < 0.5 * s).mean() * 100),
        "p_ruin": float(res["ruined"].mean() * 100),
        "mean_end": float(eq.mean()),
        "median_end": float(np.median(eq)),
        "median_drawdown_pct": float(np.median(res["mdd"]) * 100),
        "mean_trades": float(res["n_trades"].mean()),
    }
