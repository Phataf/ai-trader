"""Modèles de cycle sur 52 semaines, semaines tirées par la méthode « trades » (voir weekly.py).

- FIXE : chaque semaine repart de 100 USD ; le propriétaire retire les gains et recharge les pertes lui-même.
- CAPITALISATION : le capital est reporté d'une semaine à l'autre, sans aucun apport.
- SECURISATION : capital reporté ; une part du gain de chaque semaine gagnante passe en réserve non tradée.
Dans les trois cas, le trading de la semaine s'arrête dès que le capital de la semaine atteint +100 %.
"""

from __future__ import annotations

import numpy as np

from .weekly import TradeBook, run_weeks, sample_iid_weeks


def simulate_cycles(book: TradeBook, f: float, params: dict, seed: int) -> dict:
    cp = params["cycles"]
    start = params["account"]["start_capital"]
    ruin = params["account"]["ruin_threshold"]
    n, horizon, share = cp["paths"], cp["horizon_weeks"], cp["secure_fraction"]
    rng = np.random.default_rng(seed)
    weeks = [sample_iid_weeks(book, n, rng) for _ in range(horizon)]

    # FIXE
    net = np.zeros(n)
    deposits = np.full(n, start)
    for idx in weeks:
        r = run_weeks(book, idx, f, "stop200", start)
        net += r["eq"] - start
        deposits += np.maximum(start - r["eq"], 0.0)

    # CAPITALISATION
    cap = np.full(n, start)
    for idx in weeks:
        alive = cap > ruin
        r = run_weeks(book, idx, f, "stop200", cap)
        cap = np.where(alive, r["eq"], cap)

    # SECURISATION
    sec = np.full(n, start)
    reserve = np.zeros(n)
    for idx in weeks:
        alive = sec > ruin
        r = run_weeks(book, idx, f, "stop200", sec)
        gain = np.maximum(r["eq"] - sec, 0.0)
        new = np.where(gain > 0, sec + (1 - share) * gain, r["eq"])
        reserve += np.where(alive, share * gain, 0.0)
        sec = np.where(alive, new, sec)

    total_sec = sec + reserve
    return {
        "fixed_median_net": float(np.median(net)),
        "fixed_p_net_positive": float((net > 0).mean() * 100),
        "fixed_median_deposits": float(np.median(deposits)),
        "fixed_mean_net": float(net.mean()),
        "capitalisation_median_final": float(np.median(cap)),
        "capitalisation_p_ruin": float((cap <= ruin).mean() * 100),
        "capitalisation_p_above_start": float((cap > start).mean() * 100),
        "securing_median_total": float(np.median(total_sec)),
        "securing_p_above_start": float((total_sec > start).mean() * 100),
    }
