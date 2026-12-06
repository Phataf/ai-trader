"""Stratégies de référence, paramètres fixés à l'avance (aucune optimisation).

- ORB : cassure du premier chandelier de 5 minutes à l'ouverture de New York (règles de Zarattini et Aziz, 2023),
  objectif 10 R ou clôture de la séance ; et son témoin à direction tirée au hasard.
- MOM : cassure d'un canal de Donchian 20 en M15, stop 1,5 ATR, objectif 3 ATR (2 R), sortie au plus tard 4 heures après.
- REV : retour à la moyenne sur bandes de Bollinger 20/2 en M15, stop 1,5 ATR, objectif la moyenne, 4 heures au plus.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from .engine import Market, trade_record


def orb(mkt: Market, p: dict, random_dir: bool = False) -> list[dict]:
    rng = np.random.default_rng(p["random_seed"])
    ny = mkt.t.tz_convert("America/New_York")
    mins = ny.hour * 60 + ny.minute
    df = pd.DataFrame({"i": np.arange(len(ny)), "m": mins, "d": ny.date})
    start, entry_min, exit_min = p["range_start_ny_min"], p["entry_ny_min"], p["exit_ny_min"]
    out: list[dict] = []
    for _, g in df.groupby("d"):
        first = g[(g.m >= start) & (g.m < entry_min)]
        if len(first) < entry_min - start:
            continue
        nxt = g[g.m == entry_min]
        last = g[(g.m >= entry_min) & (g.m <= exit_min)]
        if len(nxt) == 0 or len(last) < 30:
            continue
        i0, i4 = int(first.i.iloc[0]), int(first.i.iloc[-1])
        o, c = mkt.o[i0], mkt.c[i4]
        hi, lo = mkt.h[i0 : i4 + 1].max(), mkt.l[i0 : i4 + 1].min()
        if hi - lo <= 0 or abs(c - o) < p["doji_filter"] * (hi - lo):
            continue
        d = int(np.sign(c - o))
        if random_dir:
            d = int(rng.choice([-1, 1]))
        ie, il = int(nxt.i.iloc[0]), int(last.i.iloc[-1])
        stop = lo if d == 1 else hi
        entry_est = mkt.o[ie] + d * (mkt.half[ie] + mkt.slip)
        risk = abs(entry_est - stop)
        rt_cost = 2 * (mkt.half[ie] + mkt.slip)
        if (entry_est - stop) * d <= 0 or risk < p["min_risk_cost_multiple"] * rt_cost:
            continue
        target = entry_est + d * p["target_R"] * risk
        rec = trade_record(mkt, ie, d, stop, target, il, "ORB-random" if random_dir else "ORB")
        if rec:
            out.append(rec)
    return out


def _m15(mkt: Market, p: dict) -> pd.DataFrame:
    df = (
        mkt.df.resample("15min", label="left", closed="left")
        .agg({"open": "first", "high": "max", "low": "min", "close": "last"})
        .dropna()
    )
    pc = df.close.shift(1)
    tr = pd.concat([df.high - df.low, (df.high - pc).abs(), (df.low - pc).abs()], axis=1).max(axis=1)
    df["atr"] = tr.rolling(p["atr"]).mean()
    n = p.get("donchian", p.get("bollinger"))
    df["dh"] = df.high.rolling(n).max().shift(1)
    df["dl"] = df.low.rolling(n).min().shift(1)
    df["sma"] = df.close.rolling(n).mean()
    df["sd"] = df.close.rolling(n).std()
    return df


def bar_strategy(mkt: Market, kind: str, p: dict) -> list[dict]:
    b = _m15(mkt, p)
    t1 = mkt.t
    out: list[dict] = []
    busy_until = None
    h0, h1 = p["entry_hours_utc"]
    eh, em = (int(x) for x in p["day_exit_utc"].split(":"))
    for ts, row in b.iterrows():
        if np.isnan(row.atr) or np.isnan(row.dh) or np.isnan(row.sd) or row.atr <= 0:
            continue
        t_sig = ts + pd.Timedelta(minutes=15)  # clôture de la barre M15
        if busy_until is not None and t_sig <= busy_until:
            continue
        if not (h0 <= t_sig.hour < h1):
            continue
        d = 0
        if kind == "MOM":
            if row.close > row.dh:
                d = 1
            elif row.close < row.dl:
                d = -1
        else:
            k = p["bollinger_k"]
            if row.close < row.sma - k * row.sd:
                d = 1
            elif row.close > row.sma + k * row.sd:
                d = -1
        if d == 0:
            continue
        ie = int(t1.searchsorted(t_sig))
        if ie >= len(t1) or (t1[ie] - t_sig) > pd.Timedelta(minutes=5):
            continue
        day_end = t_sig.normalize() + pd.Timedelta(hours=eh, minutes=em)
        il = min(ie + p["max_bars_m1"] - 1, int(t1.searchsorted(day_end, side="right")) - 1)
        if il <= ie:
            continue
        mid = mkt.o[ie]
        stop = mid - d * p["stop_atr"] * row.atr
        if kind == "MOM":
            target = mid + d * p["target_atr"] * row.atr
        else:
            target = row.sma
            if (target - mid) * d <= 0:
                continue
        rec = trade_record(mkt, ie, d, stop, target, il, kind)
        if rec:
            out.append(rec)
            busy_until = rec["exit_time"]
    return out


def all_trades(data_dir: Path, params: dict, spread_factor: float = 1.0) -> pd.DataFrame:
    rows: list[dict] = []
    sp = params["strategies"]
    for sym in ["US500.cash", "XAUUSD", "EURUSD"]:
        mkt = Market(data_dir, sym, params, spread_factor)
        rows += orb(mkt, sp["ORB"])
        rows += orb(mkt, sp["ORB"], random_dir=True)
        if sym != "US500.cash":
            rows += bar_strategy(mkt, "MOM", sp["MOM"])
            rows += bar_strategy(mkt, "REV", sp["REV"])
    tr = pd.DataFrame(rows)
    ids = {(c["symbol"], c["strategy"]): c["id"] for c in params["configurations"]}
    tr["config"] = [ids[(s, k)] for s, k in zip(tr.sym, tr.strategy)]
    return tr
