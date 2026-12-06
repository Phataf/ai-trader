"""Monte-Carlo paramétrique : trades gagnants à +b R (probabilité p) ou perdants à -1 R, coûts inclus.

Semaine de N trades, risque f du capital courant par trade, arrêt à +100 % ou à la ruine (-90 %).
L'avantage net par trade E(R) fixe p = (E + 1) / (b + 1).
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def kelly_binary(edge: float, b: float) -> float:
    """Fraction de Kelly exacte pour un pari gagnant b (probabilité p) ou perdant 1."""
    p = (edge + 1) / (b + 1)
    return max(0.0, (p * (b + 1) - 1) / b)


def theory_grid(params: dict) -> pd.DataFrame:
    tp = params["theory"]
    rng = np.random.default_rng(tp["seed"])
    n = tp["weeks_per_case"]
    rows = []
    for b in tp["payoffs"]:
        for edge in tp["edges"]:
            p = (edge + 1) / (b + 1)
            for n_trades in tp["trades_per_week"]:
                for f in tp["risk_grid"]:
                    eq = np.full(n, 100.0)
                    hi = eq.copy()
                    done = np.zeros(n, bool)
                    for _ in range(n_trades):
                        win = rng.random(n) < p
                        r = np.where(win, b, -1.0)
                        act = ~done
                        eq[act] = eq[act] * (1 + f * r[act])
                        hi = np.maximum(hi, eq)
                        done |= (eq >= 200) | (eq <= 10)
                    rows.append(
                        {
                            "payoff_b": b,
                            "edge_R": edge,
                            "p_win_pct": round(p * 100, 1),
                            "trades_per_week": n_trades,
                            "risk_pct": int(round(f * 100)),
                            "p_touch_100": float((hi >= 200).mean() * 100),
                            "p_ruin": float((eq <= 10).mean() * 100),
                            "p_losing_week": float((eq < 100).mean() * 100),
                            "median_end": float(np.median(eq)),
                            "kelly_pct": kelly_binary(edge, b) * 100,
                        }
                    )
    return pd.DataFrame(rows)
