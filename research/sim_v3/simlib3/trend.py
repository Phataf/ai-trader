"""Suivi de tendance quotidien (canal de Donchian), positions tenues plusieurs jours ou semaines.

Règles fixées d'avance, sans optimisation :
- barres quotidiennes par date du serveur (heure de New York + 7 h) ;
- signal à la clôture du jour d : achat si la clôture dépasse le plus haut des 20 jours précédents, vente si elle passe
  sous le plus bas ;
- entrée le jour suivant à 02:00 (heure du serveur), stop initial à 2 ATR(20), jamais élargi ;
- stop vérifié minute par minute sur les barres M1 (prix acheteur et vendeur, glissement, écart d'ouverture) ;
- sortie au signal opposé du canal de 10 jours, exécutée le lendemain à 02:00 ;
- variante « W » : clôture forcée à la dernière minute du vendredi, pour mesurer l'effet d'une échéance hebdomadaire ;
- témoin « RND » : mêmes jours de signal, direction tirée au hasard, mêmes règles de sortie ;
- swaps par nuit, triplés la nuit du mercredi au jeudi, d'après les caractéristiques du serveur tiers (à remplacer par
  ceux de XM, relevés au lot 1).
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def server_time(t_utc: pd.DatetimeIndex, offset_hours: int) -> pd.DatetimeIndex:
    ny = t_utc.tz_convert("America/New_York").tz_localize(None)
    return ny + pd.Timedelta(hours=offset_hours)


def daily_frame(mkt, offset_hours: int, entry_hhmm: str) -> tuple[pd.DataFrame, np.ndarray]:
    srv = server_time(mkt.t, offset_hours)
    date = srv.normalize()
    df = pd.DataFrame({"o": mkt.o, "h": mkt.h, "l": mkt.l, "c": mkt.c, "i": np.arange(len(srv)), "date": date})
    g = df.groupby("date", sort=True)
    bars = pd.DataFrame(
        {"o": g.o.first(), "h": g.h.max(), "l": g.l.min(), "c": g.c.last(), "i0": g.i.first(), "i1": g.i.last()}
    )
    hh, mm = (int(x) for x in entry_hhmm.split(":"))
    late = df[(srv.hour * 60 + srv.minute) >= hh * 60 + mm]
    bars["ie"] = late.groupby("date").i.first().reindex(bars.index)
    bars["ie"] = bars.ie.fillna(bars.i0).astype(int)
    day_of_bar = np.empty(len(srv), dtype=int)
    for k, (a, b) in enumerate(zip(bars.i0.to_numpy(), bars.i1.to_numpy())):
        day_of_bar[a : b + 1] = k
    return bars, day_of_bar


def trend_trades(mkt, spec: pd.Series, p: dict, offset_hours: int, variant: str, swap_mult: float) -> list[dict]:
    """variant : 'base', 'random' (témoin) ou 'weekly' (clôture forcée le vendredi)."""
    bars, day_of_bar = daily_frame(mkt, offset_hours, p["entry_server_time"])
    n = len(bars)
    H, L, C = bars.h.to_numpy(), bars.l.to_numpy(), bars.c.to_numpy()
    pc = np.r_[np.nan, C[:-1]]
    tr = np.nanmax(np.c_[H - L, np.abs(H - pc), np.abs(L - pc)], axis=1)
    atr = pd.Series(tr).rolling(p["atr_days"]).mean().to_numpy()
    ne, nx = p["entry_channel_days"], p["exit_channel_days"]
    hh_e = pd.Series(H).rolling(ne).max().shift(1).to_numpy()
    ll_e = pd.Series(L).rolling(ne).min().shift(1).to_numpy()
    hh_x = pd.Series(H).rolling(nx).max().shift(1).to_numpy()
    ll_x = pd.Series(L).rolling(nx).min().shift(1).to_numpy()
    i1 = bars.i1.to_numpy()
    ie_day = bars.ie.to_numpy()
    dates = bars.index
    weekday = dates.weekday.to_numpy()
    # dernier jour de la semaine de cotation : le jour suivant tombe une autre semaine (ou fin des données)
    iso = dates.isocalendar()
    wk = iso.year.to_numpy() * 100 + iso.week.to_numpy()
    last_of_week = np.r_[wk[1:] != wk[:-1], True]
    point = float(spec["point"])
    swap_per_unit = {1: float(spec["swap_long"]) * point * swap_mult, -1: float(spec["swap_short"]) * point * swap_mult}
    rng = np.random.default_rng(p["random_seed"])
    slip = mkt.slip
    out: list[dict] = []
    day = 0
    while day < n - 1:
        if np.isnan(atr[day]) or np.isnan(hh_e[day]) or atr[day] <= 0:
            day += 1
            continue
        sig = 1 if C[day] > hh_e[day] else (-1 if C[day] < ll_e[day] else 0)
        if sig == 0:
            day += 1
            continue
        d = int(rng.choice([-1, 1])) if variant == "random" else sig
        k0 = day + 1
        ie = int(ie_day[k0])
        entry = mkt.o[ie] + d * (mkt.half[ie] + slip)
        stop = mkt.o[ie] - d * p["stop_atr"] * atr[day]
        risk = abs(entry - stop)
        if risk <= 0:
            day += 1
            continue
        swaps = 0.0
        mtm: list[float] = []
        exit_px = None
        why = ""
        exit_day_pending = -1
        i = ie
        cur_day = k0
        last_i = len(mkt.o) - 1
        while i <= last_i:
            dk = day_of_bar[i]
            if dk != cur_day:  # passage d'une nuit avec la position ouverte
                nights = 3 if weekday[cur_day] == 2 else 1
                swaps += nights * swap_per_unit[d]
                cur_day = dk
            if exit_day_pending == dk and i == ie_day[dk]:
                exit_px = mkt.o[i] - d * (mkt.half[i] + slip)
                why = "canal"
                break
            hs = mkt.half[i]
            if d == 1:
                if mkt.l[i] - hs <= stop:
                    exit_px = min(stop, mkt.o[i] - hs) - slip
                    why = "stop"
                    break
            else:
                if mkt.h[i] + hs >= stop:
                    exit_px = max(stop, mkt.o[i] + hs) + slip
                    why = "stop"
                    break
            if i == i1[dk]:  # clôture du jour : valorisation et décision de sortie
                mid = mkt.c[i]
                mtm.append((d * (mid - entry) - (hs + slip) + swaps) / risk)
                if variant == "weekly" and last_of_week[dk]:
                    exit_px = mid - d * (hs + slip)
                    why = "vendredi"
                    break
                if dk == n - 1:
                    exit_px = mid - d * (hs + slip)
                    why = "fin des données"
                    break
                if (d == 1 and C[dk] < ll_x[dk]) or (d == -1 and C[dk] > hh_x[dk]):
                    exit_day_pending = dk + 1
            i += 1
        if exit_px is None:
            break
        exit_day = int(day_of_bar[i])
        r_net = (d * (exit_px - entry) + swaps) / risk
        cost_r = 2 * (mkt.half[ie] + slip) / risk
        # valorisation quotidienne : une valeur par clôture de jour, de l'entrée à la sortie ; la dernière est le résultat
        n_days = exit_day - k0 + 1
        mtm = [*mtm, r_net][:n_days] if len(mtm) >= n_days else mtm + [r_net] * (n_days - len(mtm))
        mtm[-1] = r_net
        out.append(
            {
                "sym": mkt.sym,
                "variant": variant,
                "entry_time": mkt.t[ie],
                "exit_time": mkt.t[i],
                "dir": d,
                "entry": entry,
                "exit": exit_px,
                "stop": stop,
                "risk": risk,
                "R": r_net,
                "cost_R": cost_r,
                "swap_R": swaps / risk,
                "gross_R": r_net + cost_r - swaps / risk,
                "why": why,
                "hold_days": n_days - 1,
                "mtm": mtm,
            }
        )
        day = exit_day
    return out
