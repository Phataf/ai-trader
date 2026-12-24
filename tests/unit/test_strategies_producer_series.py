"""Une série que la stratégie lit et qui manque refuse le démarrage du producteur.

Sans ce contrôle, il démarrait, tournait sans rien signaler, puis s'arrêtait à la première cassure : la série D1 de
``trend-breakout`` n'est lue qu'à ce moment-là."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from tests.strategy_start_support import SESSION
from tests.unit.test_strategies_producer import Publisher, Source, closing, producer, source, spread_bars
from traderia.config.strategy_sim import load_strategy_sim_config
from traderia.core.contracts import Bar, DataOrigin
from traderia.core.contracts.market import Timeframe
from traderia.core.ports import FixedClock
from traderia.strategies.producer import ProducerError
from traderia.strategy_runtime import producer as root

pytestmark = pytest.mark.unit

STRATEGY = Path(__file__).resolve().parents[2] / "config" / "ops" / "strategy-sim.yaml"
NOW = closing(spread_bars()[-1])


def no_engine(*_: Any) -> Any:
    return None


class WithoutDaily(Source):
    """Jeu sans série D1, comme ``DatasetBars`` devant une unité que la configuration ne nomme pas."""

    def closed_bars(self, symbol: str, timeframe: Timeframe, *, until: datetime, count: int) -> tuple[Bar, ...]:
        if timeframe == "D1":
            raise LookupError("aucun jeu pour l'unité D1")
        return super().closed_bars(symbol, timeframe, until=until, count=count)


def test_every_series_of_the_strategy_is_read_and_nothing_is_published() -> None:
    feed, publisher = source(), Publisher()
    producer(feed, publisher, FixedClock(NOW)).check_series()
    assert feed.asked == [NOW, NOW] and publisher.published == []


def test_a_missing_series_is_raised_at_once() -> None:
    feed = WithoutDaily({("TEST", "H1"): spread_bars()})
    with pytest.raises(LookupError, match="D1"):
        producer(feed, Publisher(), FixedClock(NOW)).check_series()


@pytest.mark.parametrize("empty", ["H1", "D1"])
def test_a_series_without_any_closed_bar_is_refused(empty: Timeframe) -> None:
    feed = source()
    feed.series["TEST", empty] = []
    with pytest.raises(ProducerError, match=empty):
        producer(feed, Publisher(), FixedClock(NOW)).check_series()


def test_a_series_of_another_origin_is_refused() -> None:
    feed = source()
    daily = feed.series["TEST", "D1"]
    feed.series["TEST", "D1"] = [b.model_copy(update={"data_origin": DataOrigin.EXTERNAL_HISTORICAL}) for b in daily]
    with pytest.raises(ProducerError, match="SIMULATED"):
        producer(feed, Publisher(), FixedClock(NOW)).check_series()


def test_the_root_checks_the_series_before_it_gives_the_producer(monkeypatch: pytest.MonkeyPatch) -> None:
    """Configuration livrée, jeu M15 seul : le démarrage est refusé, avant toute passe."""
    asked: list[Timeframe] = []

    class Only15Minutes:
        data_origin = DataOrigin.SIMULATED

        def closed_bars(self, symbol: str, timeframe: Timeframe, *, until: datetime, count: int) -> tuple[Bar, ...]:
            asked.append(timeframe)
            if timeframe != "M15":
                raise LookupError(f"aucun jeu pour l'unité {timeframe}")
            sample = spread_bars()[-1]
            return (sample.model_copy(update={"symbol": symbol, "timeframe": timeframe}),)

    class NoHistory:
        def __init__(self, *_: object) -> None: ...

        def live_intents(self, *_: object, **__: object) -> tuple[()]:
            return ()

    monkeypatch.setattr(root, "ContractStore", NoHistory)
    monkeypatch.setattr(root, "PgIntentPublisher", lambda *_: Publisher())
    config = load_strategy_sim_config(STRATEGY)
    with pytest.raises(LookupError, match="D1"):
        root.open_producer(
            config, SESSION, FixedClock(NOW), open_engine=no_engine, open_bars=lambda *_: Only15Minutes()
        )
    assert "D1" in asked


def test_the_root_reads_its_own_intents_only() -> None:
    """Le rôle de la stratégie ne lit pas les commandes (migration 0014) : la racine relit ses intentions encore
    valables, jamais la lecture du contrôle, qui interroge aussi les commandes."""
    source = Path(root.__file__).read_text(encoding="utf-8")
    assert "live_intents" in source and "intent_history" not in source
