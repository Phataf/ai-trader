"""trend-breakout 1.1.0 en direct : la cotation reçue après la clôture est la bonne ancre.

En direct, ``now`` est l'instant de la clôture et la cotation est le dernier tick du courtier ; celui qui arrive après
la clôture est le prix auquel l'ordre au marché s'exécute. Une cotation antérieure à la clôture est refusée (T3) ; une
cotation postérieure est acceptée, et les distances se comptent depuis elle. Données fictives, provenance SIMULATED ;
ce test est technique et n'affirme aucun avantage de marché."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from tests.unit.test_strategies_execution_anchor import QuotedView, breakout, decide
from tests.unit.test_strategies_library import RISING, UP
from traderia.core.contracts import Side

D = Decimal


def test_a_quote_received_two_seconds_after_the_close_is_the_anchor() -> None:
    view = breakout(UP, RISING, "100.52", "100.55")
    assert view.tick is not None
    moment = view.now + timedelta(seconds=2)
    later = view.tick.model_copy(update={"time_utc": moment, "time_msc": int(moment.timestamp() * 1000)})
    (intent,) = decide(QuotedView(view.now, view.series, later))
    assert intent.side is Side.BUY
    assert intent.created_at == view.now  # l'intention reste datée de la décision, pas du tick
    assert (intent.stop_loss, intent.take_profit) == (D("100.15"), D("101.15"))  # depuis la demande 100,55
