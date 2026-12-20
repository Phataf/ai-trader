"""mean-reversion 1.1.0 : stop compté depuis la cotation exécutable, objectif à la moyenne.

Avant 1.1.0, le stop partait de la clôture de la barre (l'offre) : un achat exécuté à la demande, après le mouvement
depuis la clôture, prenait un risque différent de celui conçu (0,85 à 1,33 fois dans la séance simulée), et achats et
ventes n'étaient pas traités pareil. L'objectif reste un niveau absolu : la moyenne lue à la décision. Données
fictives, provenance SIMULATED ; ces tests sont techniques et n'affirment aucun avantage de marché."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from tests.lab_backtest_support import MONDAY, bar
from tests.simulated_session_support import EURUSD, PARAMETERS, SimulatedSession
from tests.unit.test_strategies_execution_anchor import QuotedView, quote
from tests.unit.test_strategies_library import Book, specification
from traderia.core.contracts import Bar, Side, Tick, TradeIntent
from traderia.core.contracts.market import Timeframe
from traderia.lab.library import BACKTEST_CONTEXT
from traderia.strategies import MEAN_REVERSION, CompositionError, build_strategy
from traderia.strategies.components import COMPONENTS, deviation, mean_close, price_quantum

D = Decimal
H1 = timedelta(hours=1)
REVERSION = specification(MEAN_REVERSION, lookback=10)


def reversion(last: str, bid: str | None, ask: str | None = None, *, late: timedelta = timedelta(0)) -> QuotedView:
    """Clôtures 99 et 101 en alternance (moyenne 100, écart type 1), puis ``last`` ; cotation à la décision."""
    closes = ["99.00", "101.00"] * 5 + [last]
    bars: list[Bar] = [bar(MONDAY + H1 * i, c, c, c, c) for i, c in enumerate(closes)]
    now = MONDAY + H1 * len(closes)
    tick = None if bid is None else quote(now + late, bid, ask or bid)
    series: Mapping[tuple[str, Timeframe], Sequence[Bar]] = {("TEST", "H1"): bars}
    return QuotedView(now, series, tick)


def decide(view: QuotedView) -> list[TradeIntent]:
    return list(build_strategy(REVERSION, BACKTEST_CONTEXT).on_bar(view, Book()))


# --- M1, M2 : stop depuis la cotation exécutable, objectif à la moyenne -----------------------------------------------


def test_m1_a_buy_stop_is_counted_from_the_ask_and_its_target_is_the_mean() -> None:
    """Clôture 98 : deux écarts types sous la moyenne 100 ; stop 2 x 1 sous la demande 98,02."""
    (intent,) = decide(reversion("98.00", "98.00", "98.02"))
    assert intent.side is Side.BUY
    assert (intent.stop_loss, intent.take_profit) == (D("96.02"), D("100.00"))


def test_m2_a_sell_stop_is_counted_from_the_bid_and_its_target_is_the_mean() -> None:
    (intent,) = decide(reversion("102.50", "102.48", "102.50"))
    assert intent.side is Side.SELL
    assert (intent.stop_loss, intent.take_profit) == (D("104.48"), D("100.00"))


def test_m1_m2_the_stop_distance_is_the_designed_one_whatever_the_gap() -> None:
    for bid, ask in (("98.00", "98.00"), ("97.80", "97.83"), ("98.30", "98.36")):
        (intent,) = decide(reversion("98.00", bid, ask))
        assert (D(ask) - intent.stop_loss, intent.take_profit) == (D("2.00"), D("100.00"))
    for bid, ask in (("102.50", "102.50"), ("102.20", "102.23"), ("102.80", "102.84")):
        (intent,) = decide(reversion("102.50", bid, ask))
        assert (intent.stop_loss - D(bid), intent.take_profit) == (D("2.00"), D("100.00"))


# --- M3 : sans cotation à jour, aucune entrée -------------------------------------------------------------------------


def test_m3_no_quote_no_entry() -> None:
    assert decide(reversion("98.00", None)) == []


def test_m3_a_quote_older_than_the_decision_gives_no_entry() -> None:
    assert decide(reversion("98.00", "98.00", "98.02", late=-timedelta(milliseconds=1))) == []


def test_m3_a_quote_after_the_close_is_the_anchor() -> None:
    (intent,) = decide(reversion("98.00", "98.10", "98.12", late=timedelta(seconds=2)))
    assert (intent.stop_loss, intent.take_profit) == (D("96.12"), D("100.00"))


# --- M4 : prix exécutable déjà à la moyenne ou au-delà : aucune entrée ------------------------------------------------


@pytest.mark.parametrize(("bid", "ask"), [("99.98", "100.00"), ("100.40", "100.42")])
def test_m4_no_buy_when_the_ask_is_already_at_or_past_the_mean(bid: str, ask: str) -> None:
    assert decide(reversion("98.00", bid, ask)) == []


@pytest.mark.parametrize(("bid", "ask"), [("100.00", "100.02"), ("99.50", "99.52")])
def test_m4_no_sell_when_the_bid_is_already_at_or_past_the_mean(bid: str, ask: str) -> None:
    assert decide(reversion("102.50", bid, ask)) == []


# --- M5 : version des composants --------------------------------------------------------------------------------------


def test_m5_the_stop_component_carries_version_1_1_0_and_the_target_keeps_1_0_0() -> None:
    assert COMPONENTS["deviation-stop"].component_version == "1.1.0"
    assert COMPONENTS["mean-target"].component_version == "1.0.0"  # même niveau : la moyenne lue à la décision


def test_m5_a_spec_built_with_the_close_anchored_stop_is_refused() -> None:
    old = tuple(
        c.model_copy(update={"component_version": "1.0.0"}) if c.component_id == "deviation-stop" else c
        for c in REVERSION.components
    )
    with pytest.raises(CompositionError):
        build_strategy(REVERSION.model_copy(update={"components": old}), BACKTEST_CONTEXT)


# --- M6 : séance simulée ----------------------------------------------------------------------------------------------


class Recorder:
    """Enveloppe d'une stratégie : consigne, pour chaque intention, les barres et la cotation de sa décision."""

    def __init__(self, inner: object) -> None:
        self.inner = inner
        self.seen: list[tuple[TradeIntent, tuple[Bar, ...], Tick | None, datetime]] = []

    def __getattr__(self, name: str) -> object:
        return getattr(self.inner, name)

    def on_bar(self, view: QuotedView, book: Book) -> Sequence[TradeIntent]:
        found: Sequence[TradeIntent] = self.inner.on_bar(view, book)  # type: ignore[attr-defined]
        for intent in found:
            if intent.source.strategy_id == MEAN_REVERSION.strategy_id:
                lookback = int(PARAMETERS[MEAN_REVERSION.strategy_id]["lookback"])
                bars = view.bars(EURUSD, "M15", lookback + 1)
                self.seen.append((intent, bars, view.quote(EURUSD), view.now))
        return found


def test_m6_simulated_session_reversion_stops_sit_at_the_designed_distance_from_the_quote() -> None:
    """Chaque entrée : stop à stop_deviations écarts types de la cotation de sa décision, au pas près ; objectif à la
    moyenne. La séance n'affirme aucun avantage ; elle prouve le circuit."""
    plain = SimulatedSession()
    recorders = tuple(Recorder(s) for s in plain.strategies)
    SimulatedSession(strategies=recorders).run()  # type: ignore[arg-type]
    seen = [entry for r in recorders for entry in r.seen]
    assert seen
    stops = D(str(PARAMETERS[MEAN_REVERSION.strategy_id]["stop_deviations"]))
    for intent, bars, tick, now in seen:
        assert tick is not None and tick.time_utc >= now
        previous = bars[:-1]
        quantum = price_quantum(bars)
        anchor = tick.ask if intent.side is Side.BUY else tick.bid
        sign = 1 if intent.side is Side.BUY else -1
        assert intent.take_profit is not None
        assert abs(sign * (anchor - intent.stop_loss) - stops * deviation(previous)) <= quantum / 2
        assert abs(intent.take_profit - mean_close(previous)) <= quantum / 2
