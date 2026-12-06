"""Trajectoires de capital sur plusieurs horizons, jour de trading par jour de trading.

Un trade est rattaché à son jour d'entrée ; il emporte son résultat réel, sa durée de détention en jours et sa
valorisation à chaque clôture quotidienne. Une trajectoire est une suite de jours sources :
- trajectoires historiques continues : jours consécutifs réels, une trajectoire par jour de départ ;
- bootstrap stationnaire par blocs (Politis et Romano, 1994) : blocs de jours consécutifs de longueur géométrique
  (moyenne L jours), ce qui conserve l'enchaînement des trades, la volatilité groupée et les régimes à l'intérieur des
  blocs ; L = 1 correspond à des jours indépendants (hypothèse naïve, montrée pour comparaison).

Règles de compte (identiques à sim_v2) : risque f du capital servant au dimensionnement par trade ; marge plafonnée à
50 % du capital de trading ; taille arrondie vers le bas au pas ; trade ignoré sous la taille minimale ; une position à
la fois par stratégie ; plus aucune entrée quand le capital de trading tombe à 10 % du départ (perte quasi totale).
Aucune clôture forcée en fin de période : la valeur de fin de période inclut les positions ouvertes valorisées à la
clôture.

Politiques de gestion des bénéfices (objectif = +100 % du capital de départ) :
- proportionnel : le risque s'applique au capital courant, les tailles grandissent avec les gains ;
- plafonné : le risque s'applique au plus au capital de référence (100 USD) ;
- sécurisation : à chaque doublement du capital de trading depuis la dernière référence, la moitié du gain passe en
  réserve, hors trading ;
- arrêt : plus aucune entrée après l'objectif ;
- réduction : risque par trade divisé par deux après l'objectif.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


class Book:
    def __init__(self, tr: pd.DataFrame, n_days: int, acc: dict):
        tr = tr.sort_values("entry_time").reset_index(drop=True)
        sym = tr.sym.iloc[0]
        self.n = len(tr)
        self.R = tr.R.to_numpy(float)
        self.risk = tr.risk.to_numpy(float)
        self.entry = tr.entry.to_numpy(float)
        self.hold = tr.hold_days.to_numpy(int)
        self.min_units = float(acc["min_units"][sym])
        self.lev = float(acc["leverage"][sym])
        self.margin_cap = float(acc["margin_cap_fraction"])
        width = int(self.hold.max()) + 1
        self.M = np.empty((self.n, width))
        for j, m in enumerate(tr.mtm):
            m = np.asarray(m, float)
            self.M[j, : len(m)] = m
            self.M[j, len(m) :] = m[-1]
        lists = [[] for _ in range(n_days)]
        for j, dday in enumerate(tr.entry_day.to_numpy(int)):
            lists[dday].append(j)
        k = max(1, max(len(x) for x in lists))
        self.table = np.full((n_days, k), -1, dtype=int)
        for dday, x in enumerate(lists):
            self.table[dday, : len(x)] = x


def historical_paths(n_days: int, h: int) -> np.ndarray:
    starts = np.arange(n_days - h + 1)
    return starts[:, None] + np.arange(h)[None, :]


def stationary_bootstrap(n_days: int, n_paths: int, h: int, mean_block: float, rng: np.random.Generator) -> np.ndarray:
    D = np.empty((n_paths, h), dtype=int)
    D[:, 0] = rng.integers(0, n_days, n_paths)
    new = rng.random((n_paths, h)) < 1.0 / mean_block
    jump = rng.integers(0, n_days, (n_paths, h))
    for t in range(1, h):
        D[:, t] = np.where(new[:, t], jump[:, t], (D[:, t - 1] + 1) % n_days)
    return D


def simulate(
    book: Book,
    D: np.ndarray,
    f: float,
    policy: str = "proportionnel",
    pp: dict | None = None,
    start: float = 100.0,
    quasi_loss: float = 0.10,
) -> dict:
    pp = pp or {}
    n, H = D.shape
    eq = np.full(n, start)  # capital de trading réalisé
    reserve = np.zeros(n)
    ref = np.full(n, start)
    tid = np.full(n, -1)
    units_open = np.zeros(n)
    off = np.zeros(n, dtype=int)
    blocked = np.zeros(n, bool)  # plus d'entrée : perte quasi totale ou arrêt après l'objectif
    reduced = np.zeros(n, bool)
    total = np.empty((n, H))
    n_tr = np.zeros(n, dtype=int)
    floor_lvl = quasi_loss * start
    target_lvl = start * (1 + pp.get("target", 1.0))
    cap_base = start * pp.get("sizing_cap_multiple", 1.0)
    for t in range(H):
        # 1. avancer les positions ouvertes, réaliser celles qui se terminent ce jour
        has = tid >= 0
        if has.any():
            off[has] += 1
            safe = np.where(has, tid, 0)
            done = has & (off >= book.hold[safe])
            if done.any():
                eq[done] += units_open[done] * book.risk[safe[done]] * book.R[safe[done]]
                tid[done] = -1
                units_open[done] = 0.0
        # 2. entrées du jour source, dans l'ordre
        src = D[:, t]
        for k in range(book.table.shape[1]):
            c = book.table[src, k]
            valid = (c >= 0) & (tid < 0) & ~blocked
            if not valid.any():
                continue
            cs = np.where(valid, c, 0)
            base = np.minimum(eq, cap_base) if policy == "plafonné" else eq
            fe = np.where(reduced, f * pp.get("reduce_factor", 0.5), f)
            u = fe * base / book.risk[cs]
            u = np.minimum(u, book.margin_cap * eq * book.lev / book.entry[cs])
            u = np.floor(u / book.min_units + 1e-9) * book.min_units
            take = valid & (u >= book.min_units)
            if not take.any():
                continue
            n_tr += take
            intraday = take & (book.hold[cs] == 0)
            eq[intraday] = np.maximum(eq[intraday] + u[intraday] * book.risk[cs[intraday]] * book.R[cs[intraday]], 0.0)
            multi = take & (book.hold[cs] > 0)
            if multi.any():
                tid[multi] = cs[multi]
                units_open[multi] = u[multi]
                off[multi] = 0
            blocked |= eq <= floor_lvl
        # 3. valorisation à la clôture et politique de bénéfices
        has = tid >= 0
        safe = np.where(has, tid, 0)
        mtm = np.where(has, units_open * book.risk[safe] * book.M[safe, np.minimum(off, book.M.shape[1] - 1)], 0.0)
        if policy == "sécurisation":
            go = (~has) & (eq >= 2 * ref)
            if go.any():
                move = (eq[go] - ref[go]) * pp.get("secure_fraction", 0.5)
                eq[go] -= move
                reserve[go] += move
                ref[go] = eq[go]
        value = np.maximum(eq + mtm, 0.0)
        total[:, t] = value + reserve
        blocked |= value <= floor_lvl
        if policy == "arrêt":
            blocked |= total[:, t] >= target_lvl
        if policy == "réduction":
            reduced |= total[:, t] >= target_lvl
    return {"total": total, "n_trades": n_tr, "reserve": reserve}


def horizon_metrics(
    total: np.ndarray,
    h: int,
    thresholds: list[float],
    start: float = 100.0,
    quasi_loss: float = 0.10,
    monthly_costs: dict | None = None,
    days_per_month: int = 21,
) -> dict:
    X = total[:, :h]
    end = X[:, -1]
    lo = X.min(axis=1)
    peak = np.maximum.accumulate(np.c_[np.full(len(X), start), X], axis=1)[:, 1:]
    mdd = ((peak - X) / np.where(peak > 0, peak, 1.0)).max(axis=1)
    out = {
        "n_paths": int(len(X)),
        "mean_return_pct": float((end.mean() / start - 1) * 100),
        "median_return_pct": float((np.median(end) / start - 1) * 100),
        "p_end_loss": float((end < start).mean() * 100),
        "p_end_below_half": float((end < 0.5 * start).mean() * 100),
        "p_quasi_total_loss": float((lo <= quasi_loss * start).mean() * 100),
        "median_max_drawdown_pct": float(np.median(mdd) * 100),
        "p90_max_drawdown_pct": float(np.quantile(mdd, 0.9) * 100),
    }
    for x in thresholds:
        lvl = start * (1 + x)
        hit = lvl <= X
        touched = hit.any(axis=1)
        first = np.where(touched, hit.argmax(axis=1) + 1, 0)
        key = f"{int(round(x * 100))}"
        out[f"p_touch_{key}"] = float(touched.mean() * 100)
        out[f"p_end_{key}"] = float((end >= lvl).mean() * 100)
        out[f"median_days_to_{key}"] = float(np.median(first[touched])) if touched.any() else float("nan")
    for name, cost in (monthly_costs or {}).items():
        c = cost * h / days_per_month
        out[f"p_cover_costs_{name}"] = float(((end - start) >= c).mean() * 100)
        out[f"mean_net_after_costs_{name}"] = float(end.mean() - start - c)
    return out


def year_with_cycles(
    book: Book,
    D: np.ndarray,
    f: float,
    cycle_len: int | None,
    start: float = 100.0,
    policy: str = "proportionnel",
    pp: dict | None = None,
) -> dict:
    """Un an de trading. cycle_len=None : capital continu, sans remise à niveau. Sinon, à chaque fin de cycle, vous
    retirez le gain ou rechargez la perte pour revenir à 100 USD (vos décisions, jamais automatiques)."""
    n, H = D.shape
    if cycle_len is None:
        r = simulate(book, D, f, policy, pp, start=start)
        end = r["total"][:, -1]
        return {
            "net": end - start,
            "deposits": np.zeros(n),
            "withdrawals": np.maximum(end - start, 0.0),
            "ruin": (r["total"].min(axis=1) <= 0.1 * start),
        }
    deposits = np.zeros(n)
    withdrawals = np.zeros(n)
    ruin = np.zeros(n, bool)
    for c0 in range(0, H - cycle_len + 1, cycle_len):
        r = simulate(book, D[:, c0 : c0 + cycle_len], f, start=start)
        end = r["total"][:, -1]
        ruin |= r["total"].min(axis=1) <= 0.1 * start
        deposits += np.maximum(start - end, 0.0)
        withdrawals += np.maximum(end - start, 0.0)
    return {"net": withdrawals - deposits, "deposits": deposits, "withdrawals": withdrawals, "ruin": ruin}


class DailySeries:
    """Représentation quotidienne d'une stratégie tenue plusieurs jours : variation de valorisation de la position
    ouverte, en R, à chaque clôture (coûts d'entrée, de sortie et swaps compris), et risque par unité de cette position.

    Une trajectoire peut ainsi commencer alors qu'une position est déjà ouverte, comme pour un agent qui gère un
    portefeuille en continu. La taille est recalculée chaque jour sur le capital servant au dimensionnement (approximation
    d'une gestion par risque constant), avec les mêmes contraintes de marge, de pas et de taille minimale.
    """

    def __init__(self, tr: pd.DataFrame, n_days: int, acc: dict):
        sym = tr.sym.iloc[0]
        self.r = np.zeros(n_days)
        self.risk = np.full(n_days, np.nan)
        self.entry = np.full(n_days, np.nan)
        for k0, m, risk, entry in zip(
            tr.entry_day.to_numpy(int), tr.mtm, tr.risk.to_numpy(float), tr.entry.to_numpy(float)
        ):
            m = np.asarray(m, float)
            dm = np.diff(np.r_[0.0, m])
            days = k0 + np.arange(len(m))
            ok = days < n_days
            self.r[days[ok]] += dm[ok]
            self.risk[days[ok]] = risk
            self.entry[days[ok]] = entry
        self.min_units = float(acc["min_units"][sym])
        self.lev = float(acc["leverage"][sym])
        self.margin_cap = float(acc["margin_cap_fraction"])


def simulate_daily(
    s: DailySeries,
    D: np.ndarray,
    f: float,
    policy: str = "proportionnel",
    pp: dict | None = None,
    start: float = 100.0,
    quasi_loss: float = 0.10,
) -> dict:
    pp = pp or {}
    n, H = D.shape
    eq = np.full(n, start)
    reserve = np.zeros(n)
    ref = np.full(n, start)
    blocked = np.zeros(n, bool)
    reduced = np.zeros(n, bool)
    total = np.empty((n, H))
    days_in = np.zeros(n, dtype=int)
    floor_lvl = quasi_loss * start
    target_lvl = start * (1 + pp.get("target", 1.0))
    cap_base = start * pp.get("sizing_cap_multiple", 1.0)
    for t in range(H):
        src = D[:, t]
        risk = s.risk[src]
        live = ~np.isnan(risk) & ~blocked
        rk = np.where(live, risk, 1.0)
        base = np.minimum(eq, cap_base) if policy == "plafonné" else eq
        fe = np.where(reduced, f * pp.get("reduce_factor", 0.5), f)
        u = fe * base / rk
        u = np.minimum(u, s.margin_cap * eq * s.lev / np.where(live, s.entry[src], 1.0))
        u = np.floor(u / s.min_units + 1e-9) * s.min_units
        take = live & (u >= s.min_units)
        eq = np.maximum(eq + np.where(take, u * rk * s.r[src], 0.0), 0.0)
        days_in += take
        if policy == "sécurisation":
            go = eq >= 2 * ref
            move = np.where(go, (eq - ref) * pp.get("secure_fraction", 0.5), 0.0)
            eq -= move
            reserve += move
            ref = np.where(go, eq, ref)
        total[:, t] = eq + reserve
        blocked |= eq <= floor_lvl
        if policy == "arrêt":
            blocked |= total[:, t] >= target_lvl
        if policy == "réduction":
            reduced |= total[:, t] >= target_lvl
    return {"total": total, "n_trades": days_in, "reserve": reserve}
