"""Parité des intentions (jalon 2.5, incrément 4) : barres fictives et intentions attendues des stratégies de
``traderia.strategies``, à rejouer par tout appelant (moteur de backtest, parcours ``FakeBroker`` du chantier 1).

**Données fictives, provenance ``SIMULATED`` seulement ; aucune valeur de marché.** Les barres viennent d'une suite
d'entiers : elles sont identiques sur toute machine.

La comparaison porte sur l'instant, le symbole, le sens, le stop et l'objectif. Jamais sur les tailles, les exécutions
ni ``intent_id`` (le compte en fait partie). ``expected`` suppose qu'aucune exposition n'est ouverte : un appelant qui
tient un livre attend ``expected_when_free`` avec les instants où le symbole était libre.

L'appelant fournit à la stratégie l'instant **exact** d'une clôture, pas l'heure murale, et un ``has_exposure`` vrai
pour une position, un ordre en attente, une commande envoyée ou ``UNKNOWN``, ou un état illisible.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from traderia.core.contracts import Bar, DataOrigin, Side, TradeIntent
from traderia.core.contracts.lab import StrategySpec
from traderia.strategies import MEAN_REVERSION, TREND_BREAKOUT, StrategyDefinition

PARITY_SYMBOL: Final = "SIMFX"
PARITY_START: Final = datetime(2026, 1, 5, tzinfo=UTC)
H1: Final = timedelta(hours=1)
CREATED: Final = datetime(2026, 12, 13, tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class ExpectedIntent:
    at: datetime
    symbol: str
    side: Side
    stop_loss: Decimal
    take_profit: Decimal


@dataclass(frozen=True, slots=True)
class ParityCase:
    name: str
    spec: StrategySpec
    expected: tuple[ExpectedIntent, ...]

    def expected_when_free(self, free: Iterable[datetime]) -> tuple[ExpectedIntent, ...]:
        moments = set(free)
        return tuple(e for e in self.expected if e.at in moments)


def observed(intents: Iterable[TradeIntent]) -> tuple[ExpectedIntent, ...]:
    """Ce qui se compare dans une intention. Un objectif absent échoue ici : ces stratégies en posent toujours un."""
    found = []
    for i in intents:
        assert i.take_profit is not None, "intention sans objectif"
        found.append(ExpectedIntent(i.created_at, i.symbol, i.side, i.stop_loss, i.take_profit))
    return tuple(found)


def parity_bars() -> tuple[Bar, ...]:
    """240 barres horaires continues (dix jours), en centièmes entiers."""
    state, price, bars = 20261213, 10_000, []
    for i in range(240):
        points = [price]
        for _ in range(3):
            state = (1_103_515_245 * state + 12_345) % 2**31
            points.append(points[-1] + (state >> 16) % 41 - 20)
        price = points[-1]
        values = [Decimal(p).scaleb(-2) for p in points]
        bars.append(
            Bar(
                account_ref="sim-lab",
                symbol=PARITY_SYMBOL,
                timeframe="H1",
                open_time_utc=PARITY_START + H1 * i,
                open=values[0],
                high=max(values),
                low=min(values),
                close=values[-1],
                tick_volume=10,
                spread_points=0,
                data_origin=DataOrigin.SIMULATED,
            )
        )
    return tuple(bars)


def _case(definition: StrategyDefinition, parameters: dict[str, Any], rows: str) -> ParityCase:
    expected = []
    for row in rows.split("\n"):
        if row.strip():
            hour, side, stop, target = row.split()
            expected.append(
                ExpectedIntent(PARITY_START + H1 * int(hour), PARITY_SYMBOL, Side(side), Decimal(stop), Decimal(target))
            )
    spec = definition.specification(
        version="1.0.0", created_at=CREATED, parameters={**definition.defaults, "lookback": 10, **parameters}
    )
    return ParityCase(definition.strategy_id, spec, tuple(expected))


# heure de clôture depuis le début, sens, stop, objectif ; trend-breakout 1.1.0 : depuis la demande pour un achat
# (clôture + spread du scénario REALISTIC), depuis l'offre pour une vente
_BREAKOUT_ROWS = """
149 SELL 100.57 99.47
151 SELL 100.34 99.09
152 SELL 100.37 99.03
155 SELL 100.00 98.67
159 SELL 99.98 98.56
178 SELL 100.51 99.29
181 SELL 100.44 99.28
182 SELL 100.20 99.17
183 SELL 99.93 98.88
184 SELL 99.74 98.68
186 SELL 99.66 98.69
192 BUY 99.88 101.06
195 BUY 99.87 101.15
196 BUY 100.28 101.71
198 BUY 100.35 101.73
199 BUY 100.42 101.81
205 BUY 100.69 102.05
206 BUY 100.81 102.09
207 BUY 101.01 102.18
209 BUY 101.34 102.51
210 BUY 101.33 102.60
213 BUY 101.70 102.85
214 BUY 101.85 102.98
215 BUY 102.07 103.18
224 BUY 102.09 103.27
233 BUY 102.32 103.37
234 BUY 102.50 103.54
235 BUY 102.78 103.83
237 BUY 103.08 104.11
238 BUY 103.21 104.33
"""
_REVERSION_ROWS = """
12 BUY 98.82 100.13
13 BUY 98.58 100.05
20 SELL 100.20 99.58
21 SELL 100.36 99.59
26 BUY 98.49 99.58
32 SELL 100.29 99.31
33 SELL 100.70 99.33
34 SELL 101.29 99.42
35 SELL 101.77 99.55
50 SELL 101.46 100.75
51 SELL 101.90 100.77
52 SELL 102.16 100.85
64 SELL 102.35 101.71
66 SELL 102.57 101.81
69 BUY 101.05 101.90
81 BUY 100.81 101.50
82 BUY 100.68 101.47
90 BUY 100.18 100.99
91 BUY 100.09 100.90
93 BUY 99.73 100.79
103 BUY 99.59 100.27
104 BUY 99.32 100.24
105 BUY 99.13 100.16
119 BUY 98.80 99.35
125 SELL 99.86 99.23
126 SELL 99.98 99.26
127 SELL 100.21 99.29
128 SELL 100.40 99.35
129 SELL 100.70 99.42
130 SELL 100.92 99.53
141 SELL 100.90 100.23
142 SELL 101.42 100.29
149 BUY 99.61 100.68
151 BUY 99.26 100.66
155 BUY 98.79 100.25
165 SELL 99.91 99.52
166 SELL 100.00 99.55
167 SELL 100.32 99.57
168 SELL 100.68 99.62
169 SELL 101.13 99.69
170 SELL 101.31 99.81
178 BUY 99.69 100.37
182 BUY 99.41 100.23
183 BUY 99.06 100.18
184 BUY 98.72 100.12
192 SELL 100.74 99.59
195 SELL 100.99 99.77
196 SELL 101.52 99.86
205 SELL 101.60 100.79
206 SELL 101.66 100.88
207 SELL 101.91 100.92
209 SELL 102.38 101.05
214 SELL 103.00 101.60
215 SELL 103.19 101.73
233 SELL 103.03 102.29
234 SELL 103.31 102.32
235 SELL 103.72 102.35
237 SELL 104.29 102.54
238 SELL 104.58 102.68
"""

PARITY_CASES: Final = (
    _case(TREND_BREAKOUT, {"trend_lookback": 3}, _BREAKOUT_ROWS),
    _case(MEAN_REVERSION, {}, _REVERSION_ROWS),
)
