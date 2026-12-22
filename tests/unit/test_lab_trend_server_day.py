"""Fraîcheur de la tendance journalière de ``trend-breakout`` quand les barres ``D1`` suivent un autre jour du serveur
que le défaut, découpées par le vrai flux du moteur (``build_series``, ``MarketView``).

Une cassure est présentée à chaque instant de décision, avec la cotation exécutable du moteur
(``BacktestEngine.quotes``, car la stratégie s'ancre sur l'exécution) : une absence d'entrée vient donc de la seule
fraîcheur.

Limite connue, gardée telle quelle : la stratégie compte des journées de 24 heures, car elle ne connaît pas le jour du
serveur. Autour de la journée de 25 heures du passage à l'heure d'hiver, elle refuse donc d'entrer pendant une heure sur
un marché fermé le week-end, pendant deux heures (dimanche et lundi) sur un marché coté en continu. L'agent en direct
perdra les mêmes heures : il utilise le même composant (``traderia.strategies.components``).

Données SIMULATED ; aucune heure n'est celle de XM."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Final

import pytest

from tests.lab_backtest_support import SIM_SYMBOL, bar, fx_parameters
from traderia.core.contracts import Bar
from traderia.core.contracts.market import Timeframe
from traderia.lab.backtest import REALISTIC, BacktestEngine, MarketView, build_series
from traderia.lab.library import BACKTEST_CONTEXT
from traderia.lab.registry import UTC_MIDNIGHT, DayStart, ServerDay
from traderia.strategies import TREND_BREAKOUT, build_strategy

H1, M15, DAY = timedelta(hours=1), timedelta(minutes=15), timedelta(days=1)
STEPS: Final[dict[Timeframe, timedelta]] = {"H1": H1, "M15": M15}
SPRING, AUTUMN = datetime(2026, 3, 29, 1, tzinfo=UTC), datetime(2026, 10, 25, 1, tzinfo=UTC)
ORDINARY = datetime(2026, 2, 8, 1, tzinfo=UTC)  # un dimanche sans changement d'heure
ALWAYS = datetime(2020, 1, 1, tzinfo=UTC)
INSTRUMENTS: Final = {SIM_SYMBOL: fx_parameters("sim-test")}


def day_of(*starts: tuple[datetime, int]) -> ServerDay:
    """Jour du serveur fictif : chaque couple donne la date d'effet et l'heure UTC du début de la journée."""
    return ServerDay(
        server_day_id="test-day",
        version="1.0.0",
        price_source="sim-test",
        starts=tuple(DayStart(since=since, utc_minute=hour * 60) for since, hour in starts),
        basis="DECLARED_ASSUMPTION",
        reference="jour fictif des tests",
    )


CHANGING = day_of((ALWAYS, 22), (SPRING, 21), (AUTUMN, 22))
"""Serveur fictif : journée à 22 h UTC l'hiver, 21 h l'été, donc 23 heures fin mars et 25 heures fin octobre."""


class Nothing:
    """Aucune exposition ouverte : seule la fraîcheur peut empêcher une entrée."""

    def has_exposure(self, symbol: str) -> bool:
        return False


def refused(sunday: datetime, timeframe: Timeframe, day: ServerDay, is_open: Callable[[datetime], bool]) -> list[str]:
    """Instants de décision, du samedi au mercredi soir autour de ``sunday``, où une cassure haussière n'entre pas."""
    step = STEPS[timeframe]
    first = datetime(sunday.year, sunday.month, sunday.day, tzinfo=UTC) - DAY * 12
    opens = [m for i in range(int(DAY / step) * 16) if is_open(m := first + step * i)]
    spec = TREND_BREAKOUT.specification(
        version="1.0.0",
        created_at=datetime(2026, 12, 12, tzinfo=UTC),
        parameters={**TREND_BREAKOUT.defaults, "timeframe": timeframe, "lookback": 10, "trend_lookback": 3},
    )
    strategy = build_strategy(spec, BACKTEST_CONTEXT)

    def flat(moment: datetime) -> Bar:
        level = 100 + (moment - first) / DAY / 100  # hausse de 0,01 par jour : tendance nette, aucune cassure
        o, h, low, c = (f"{level + shift:.5f}" for shift in (0, 1, -1, 0))
        return bar(moment, o, h, low, c, symbol=SIM_SYMBOL, timeframe=timeframe)

    bars: list[Bar] = [flat(m) for m in opens]
    found: list[str] = []
    for i, moment in enumerate(opens):
        if moment < first + DAY * 11:
            continue
        up = bar(moment, str(bars[i].open), "106", "99", "105", symbol=SIM_SYMBOL, timeframe=timeframe)
        series = build_series([*bars[:i], up], ("D1",), day)
        engine = BacktestEngine(series, INSTRUMENTS, execution_timeframe=timeframe, target_rule="ONE_TICK_THROUGH")
        if not strategy.on_bar(MarketView(series, moment + step, engine.quotes(REALISTIC)), Nothing()):
            found.append(f"{moment + step:%a %H:%M}")
    return found


def always(_: datetime) -> bool:
    return True


def week(friday_close: int, sunday_open: int) -> Callable[[datetime], bool]:
    """Marché fermé du vendredi à ``friday_close`` au dimanche à ``sunday_open`` (heures UTC)."""

    def is_open(moment: datetime) -> bool:
        weekday, hour = moment.weekday(), moment.hour
        return not (weekday == 5 or (weekday == 4 and hour >= friday_close) or (weekday == 6 and hour < sunday_open))

    return is_open


def without(date: datetime, is_open: Callable[[datetime], bool], start: int) -> Callable[[datetime], bool]:
    """Le même marché, fermé aussi pendant la journée du serveur ouverte à ``start`` heures la veille de ``date``."""
    begin = datetime(date.year, date.month, date.day, tzinfo=UTC) - DAY + H1 * start
    return lambda moment: is_open(moment) and not begin <= moment < begin + DAY


def quarters(*days: str) -> dict[str, list[str]]:
    """Décisions de 21 h à 22 h UTC, la dernière heure de la journée du serveur, pour chacun des jours nommés."""
    minutes = {"H1": ("00",), "M15": ("00", "15", "30", "45")}
    return {timeframe: [f"{d} 21:{m}" for d in days for m in found] for timeframe, found in minutes.items()}


NONE = quarters()


@pytest.mark.parametrize("timeframe", ["H1", "M15"])
@pytest.mark.parametrize(
    ("sunday", "day", "is_open", "expected"),
    [
        (ORDINARY, CHANGING, week(22, 22), NONE),
        (ORDINARY, day_of((ALWAYS, 5)), week(22, 22), NONE),  # début le matin : le dimanche soir fait une courte barre
        (SPRING, CHANGING, week(22, 21), NONE),
        (SPRING, CHANGING, week(21, 21), NONE),  # le marché a changé d'heure avant le serveur
        (SPRING, CHANGING, always, NONE),
        (AUTUMN, CHANGING, week(21, 22), quarters("Mon")),
        (AUTUMN, CHANGING, always, quarters("Sun", "Mon")),
        (AUTUMN, UTC_MIDNIGHT, week(21, 22), NONE),
        (AUTUMN, UTC_MIDNIGHT, always, NONE),
    ],
    ids=[
        "ordinaire",
        "début à 5 h",
        "été",
        "été, marché en avance",
        "été, continu",
        "hiver",
        "hiver, continu",
        "défaut",
        "défaut, continu",
    ],
)
def test_the_trend_is_current_except_in_the_last_hour_of_autumn_days(
    sunday: datetime,
    day: ServerDay,
    is_open: Callable[[datetime], bool],
    expected: dict[str, list[str]],
    timeframe: Timeframe,
) -> None:
    """Les barres agrégées ne manquent jamais : tout refus est donc une perte. Les seuls connus suivent le passage à
    l'heure d'hiver, pendant l'heure qui précède la clôture de la journée : le lundi si le marché ferme le week-end, le
    dimanche et le lundi s'il est coté en continu."""
    assert refused(sunday, timeframe, day, is_open) == expected[timeframe]


@pytest.mark.parametrize(("sunday", "expected"), [(SPRING, []), (AUTUMN, ["Tue 21:00"])])
def test_a_holiday_next_to_a_clock_change_is_read_as_a_closure(sunday: datetime, expected: list[str]) -> None:
    """Lundi férié après le week-end du changement d'heure : quatre jours sans barre journalière au plus."""
    reopening = 21 if sunday is SPRING else 22
    closing = 22 if sunday is SPRING else 21
    market = without(sunday + DAY, week(closing, reopening), reopening)
    assert refused(sunday, "H1", CHANGING, market) == expected


@pytest.mark.parametrize("timeframe", ["H1", "M15"])
def test_in_spring_a_continuous_market_enters_for_one_hour_on_a_trend_one_day_old(timeframe: Timeframe) -> None:
    """La journée de 23 heures finit le dimanche à 21 h, mais sa barre n'est connue qu'à 22 h (24 heures après son
    ouverture). Les décisions entre les deux reposent sur la journée précédente : retard connu, jamais une lecture du
    futur."""
    step = STEPS[timeframe]
    first = SPRING.replace(hour=0) - DAY * 12
    opens = [first + step * i for i in range(int(DAY / step) * 16)]
    series = build_series([bar(m, "1", "1", "1", "1", timeframe=timeframe) for m in opens], ("D1",), CHANGING)
    late: list[str] = []
    for now in (moment + step for moment in opens if moment >= first + DAY * 11):
        last = MarketView(series, now).last("TEST", "D1")
        finished = CHANGING.start_of(CHANGING.start_of(now) - timedelta(microseconds=1))
        assert last is not None and last.open_time_utc <= finished  # jamais une journée en cours
        if last.open_time_utc != finished:
            assert finished - last.open_time_utc == DAY
            late.append(f"{now:%a %H:%M}")
    assert late == quarters("Sun")[timeframe]
    assert not set(late) & set(refused(SPRING, timeframe, CHANGING, always))  # la stratégie y entre bien
