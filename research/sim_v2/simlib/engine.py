"""Moteur de backtest sur barres M1 (prix moyens) avec coûts de type XM.

Hypothèses (voir params.yaml) :
- Les barres M1 sont des prix moyens (bid + ask) / 2 ; chaque côté paie la moitié du spread.
- Spread de base par instrument, modulé par l'heure UTC selon le profil horaire du jeu de données.
- Glissement fixe par côté sur les entrées au marché et les stops ; un écart d'ouverture au-delà du stop
  est exécuté au prix d'ouverture.
- Si le stop et l'objectif sont touchés dans la même minute, le stop est retenu (hypothèse prudente).
- Le gain d'un trade est exprimé en R : résultat divisé par le risque initial (distance entrée-stop).
- Le gain brut d'un trade est son gain net plus le coût estimé d'un aller-retour à l'entrée (cost_R),
  calculé sur le même trade.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd


def load_m1(data_dir: Path, symbol: str, offset_hours: int) -> pd.DataFrame:
    df = pd.read_csv(data_dir / f"{symbol}_m1.csv", parse_dates=["datetime"])
    df = df.set_index("datetime").sort_index()
    df = df[~df.index.duplicated(keep="first")]
    # Horodatage = heure du serveur (heure de New York + offset), converti en UTC.
    ny_local = df.index - pd.Timedelta(hours=offset_hours)
    idx = ny_local.tz_localize("America/New_York", ambiguous=True, nonexistent="shift_forward").tz_convert("UTC")
    df.index = idx
    return df[~df.index.duplicated(keep="first")]


def hourly_multipliers(data_dir: Path, symbol: str, clip: tuple[float, float]) -> dict[int, float]:
    s = pd.read_csv(data_dir / "spreads_summary.csv")
    g = s[s.symbol == symbol].set_index("hour_utc").p50
    med = g.median()
    mult = {h: 1.0 for h in range(24)}
    for h, v in g.items():
        mult[int(h)] = float(min(max(v / med, clip[0]), clip[1]))
    return mult


class Market:
    """Données M1 d'un instrument et coûts d'exécution associés."""

    def __init__(self, data_dir: Path, symbol: str, params: dict, spread_factor: float = 1.0):
        self.sym = symbol
        self.df = load_m1(data_dir, symbol, params["data"]["server_time_offset_vs_new_york_hours"])
        self.t = self.df.index
        self.o = self.df.open.to_numpy()
        self.h = self.df.high.to_numpy()
        self.l = self.df.low.to_numpy()
        self.c = self.df.close.to_numpy()
        clip = tuple(params["costs"]["hourly_multiplier_clip"])
        hm = hourly_multipliers(data_dir, symbol, clip)  # type: ignore[arg-type]
        hours = self.t.hour.to_numpy()
        base = params["costs"][symbol]["spread"] * spread_factor
        self.half = np.array([hm[int(x)] for x in hours]) * base / 2.0
        self.slip = params["costs"][symbol]["slippage"] * spread_factor**0.5

    def run_trade(self, i_entry: int, direction: int, stop: float, target: float | None, i_last: int):
        """Entrée au marché à l'ouverture de la minute i_entry ; sortie au stop, à l'objectif
        ou à la clôture de la minute i_last. direction = +1 achat, -1 vente."""
        d = direction
        entry = self.o[i_entry] + d * (self.half[i_entry] + self.slip)
        for i in range(i_entry, i_last + 1):
            hs = self.half[i]
            if d == 1:
                bid_low, bid_high, bid_open = self.l[i] - hs, self.h[i] - hs, self.o[i] - hs
                if bid_low <= stop:
                    return entry, min(stop, bid_open) - self.slip, i, "stop"
                if target is not None and bid_high >= target:
                    return entry, target, i, "target"
            else:
                ask_low, ask_high, ask_open = self.l[i] + hs, self.h[i] + hs, self.o[i] + hs
                if ask_high >= stop:
                    return entry, max(stop, ask_open) + self.slip, i, "stop"
                if target is not None and ask_low <= target:
                    return entry, target, i, "target"
        return entry, self.c[i_last] - d * (self.half[i_last] + self.slip), i_last, "time"


def trade_record(
    mkt: Market, i_entry: int, d: int, stop: float, target: float | None, i_last: int, tag: str
) -> dict | None:
    entry, px, i_exit, why = mkt.run_trade(i_entry, d, stop, target, i_last)
    risk = abs(entry - stop)
    if risk <= 0:
        return None
    r = d * (px - entry) / risk
    cost_r = 2 * (mkt.half[i_entry] + mkt.slip) / risk
    return {
        "sym": mkt.sym,
        "strategy": tag,
        "entry_time": mkt.t[i_entry],
        "exit_time": mkt.t[i_exit],
        "dir": d,
        "entry": entry,
        "exit": px,
        "stop": stop,
        "risk": risk,
        "R": r,
        "cost_R": cost_r,
        "gross_R": r + cost_r,
        "why": why,
    }
