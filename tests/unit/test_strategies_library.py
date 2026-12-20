"""Stratégies déterministes (jalon 2.5, incrément 2) : règles, garde de composition, aucune information future.

Données fictives, provenance SIMULATED. Ces tests sont techniques : ils n'affirment aucun avantage de marché."""

from __future__ import annotations

import ast
import dataclasses
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Context, Decimal, localcontext
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

import traderia.strategies as strategies_package
from tests.lab_backtest_support import MONDAY, SIM_SYMBOL, bar, fx_parameters
from tests.unit.test_lab_backtest_lookahead import comparable, decisions, simulated
from traderia.core.contracts import Bar, DataOrigin, Side, Tick, TradeIntent, TradingMode
from traderia.core.contracts.lab import StrategyComponent, StrategySpec
from traderia.core.contracts.market import Timeframe
from traderia.lab.backtest import REALISTIC, BacktestEngine, MarketView, SizingPolicy, build_series
from traderia.lab.backtest.feed import step_of
from traderia.lab.library import BACKTEST_CONTEXT, library_factory
from traderia.strategies import (
    MEAN_REVERSION,
    TREND_BREAKOUT,
    CompositionError,
    IntentContext,
    StrategyDataError,
    StrategyDefinition,
    build_strategy,
    composition,
    composition_refusals,
)
from traderia.strategies.components import COMPONENTS, deviation, price_quantum
from traderia.strategies.composition import check_origin

D = Decimal
H1 = timedelta(hours=1)
DAY = timedelta(days=1)
CREATED = datetime(2026, 12, 12, tzinfo=UTC)
DEFINITIONS = [TREND_BREAKOUT, MEAN_REVERSION]


def specification(definition: StrategyDefinition, version: str = "1.0.0", **parameters: Any) -> StrategySpec:
    return definition.specification(
        version=version, created_at=CREATED, parameters={**definition.defaults, **parameters}
    )


@dataclass
class Book:
    exposed: frozenset[str] = frozenset()

    def has_exposure(self, symbol: str) -> bool:
        return symbol in self.exposed


@dataclass
class View:
    """Lecteur minimal, sans le moteur : celui que fournirait un autre appelant."""

    now: datetime
    series: dict[tuple[str, Timeframe], Sequence[Bar]]
    symbols: tuple[str, ...] = ("TEST",)

    def bars(self, symbol: str, timeframe: Timeframe, count: int | None = None) -> tuple[Bar, ...]:
        items = tuple(self.series[symbol, timeframe])
        return items if count is None else items[-count:]

    def quote(self, symbol: str) -> Tick | None:
        """Cotation sans spread à la clôture de la dernière barre de l'unité la plus fine : l'ancre sur l'exécution
        égale alors la clôture, et les niveaux calculés à la main depuis la clôture restent ceux attendus (le décalage
        est testé à part, dans ``test_strategies_execution_anchor``)."""
        finest = min((tf for name, tf in self.series if name == symbol), key=step_of)
        latest = self.series[symbol, finest][-1]
        return Tick(
            account_ref=latest.account_ref,
            symbol=symbol,
            time_msc=int(self.now.timestamp() * 1000),
            time_utc=self.now,
            bid=latest.close,
            ask=latest.close,
            flags=0,
            data_origin=latest.data_origin,
        )


def hours(*last: tuple[str, str, str, str], flat: int = 10) -> list[Bar]:
    """``flat`` barres 99,90-100,10 closes à 100,00, puis les barres données."""
    rows = [("100.00", "100.10", "99.90", "100.00")] * flat + list(last)
    return [bar(MONDAY + H1 * i, *row) for i, row in enumerate(rows)]


def days(*closes: str) -> list[Bar]:
    return [bar(MONDAY - DAY * (len(closes) - i), c, c, c, c, timeframe="D1") for i, c in enumerate(closes)]


def breakout_view(bars: list[Bar], daily: list[Bar]) -> View:
    return View(bars[-1].open_time_utc + H1, {("TEST", "H1"): bars, ("TEST", "D1"): daily})


BREAKOUT = specification(TREND_BREAKOUT, lookback=10, trend_lookback=3)
RISING, FALLING = days("97", "98", "99", "100"), days("103", "102", "101", "100")
UP = ("100.00", "100.60", "100.00", "100.50")
DOWN = ("100.00", "100.00", "99.40", "99.50")


# --- règles, calculées à la main --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("last", "daily", "side", "stop", "target"),
    [
        (UP, RISING, Side.BUY, "100.10", "101.10"),  # amplitude 0,20 : stop 2 x 0,20, objectif 3 x 0,20
        (DOWN, FALLING, Side.SELL, "99.90", "98.90"),
    ],
)
def test_breakout_levels(last: tuple[str, str, str, str], daily: list[Bar], side: Side, stop: str, target: str) -> None:
    view = breakout_view(hours(last), daily)
    (intent,) = build_strategy(BREAKOUT, BACKTEST_CONTEXT).on_bar(view, Book())
    assert (intent.side, intent.stop_loss, intent.take_profit) == (side, D(stop), D(target))
    assert (intent.created_at, intent.expires_at) == (view.now, view.now + H1)
    assert intent.requested_risk_fraction is None


@pytest.mark.parametrize(
    ("last", "daily"),
    [
        (UP, FALLING),  # contre la tendance
        (UP, days("100", "99", "101", "100")),  # tendance nulle
        (UP, RISING[1:]),  # tendance inconnue : historique journalier incomplet
        (("100.00", "100.60", "100.00", "100.10"), RISING),  # mèche seule : la clôture égale le plus haut
    ],
)
def test_breakout_stays_out(last: tuple[str, str, str, str], daily: list[Bar]) -> None:
    assert build_strategy(BREAKOUT, BACKTEST_CONTEXT).on_bar(breakout_view(hours(last), daily), Book()) == []


def test_breakout_needs_its_whole_channel() -> None:
    view = breakout_view(hours(UP, flat=9), RISING)
    assert build_strategy(BREAKOUT, BACKTEST_CONTEXT).on_bar(view, Book()) == []


# --- fraîcheur de la tendance journalière (MONDAY : lundi 00:00 UTC) --------------------------------------------------


def daily_on(*offsets: int) -> list[Bar]:
    """Barres journalières montantes, ouvertes à ``MONDAY`` décalé de ``offsets`` jours."""
    return [
        bar(MONDAY + DAY * o, c, c, c, c, timeframe="D1")
        for o, c in zip(offsets, ("97", "98", "99", "100"), strict=True)
    ]


def breaking_out(opens: Sequence[datetime]) -> list[Bar]:
    """Barres horaires plates ouvertes à ``opens``, dans l'ordre ; la dernière sort du canal par le haut."""
    flat = ("100.00", "100.10", "99.90", "100.00")
    return [bar(o, *(UP if o == opens[-1] else flat)) for o in opens]


def hourly_until(now: datetime, closed: Sequence[int] = (), count: int = 60) -> list[Bar]:
    """Barres horaires closes à ``now``, sauf les jours ``closed``."""
    opens: list[datetime] = []
    moment = now
    while len(opens) < count:
        moment -= H1
        if (moment - MONDAY) // DAY not in closed:
            opens.append(moment)
    return breaking_out(opens[::-1])


@pytest.mark.parametrize(
    ("daily", "now", "closed", "enters"),
    [
        ((-4, -3, -2, -1), 10, (), True),  # veille présente
        ((-6, -5, -4, -3), 10, (-2, -1), True),  # week-end : aucune barre horaire samedi ni dimanche
        ((-7, -6, -5, -4), 10, (-3, -2, -1), True),  # vendredi férié puis week-end
        ((-8, -7, -6, -5), 10, (-4, -3, -2, -1), True),  # quatre jours fermés, la plus longue fermeture admise
        ((-9, -8, -7, -6), 10, (-5, -4, -3, -2, -1), False),  # cinq jours : trop ancien, même sans barre horaire
        ((-5, -4, -3, -2), 10, (), False),  # le marché était ouvert dimanche, la barre journalière manque
        ((-6, -5, -4, -3), 10, (-2,), False),  # samedi fermé, dimanche ouvert et manquant
        ((-7, -6, -5, -4), 10, (-2, -1), False),  # vendredi ouvert et manquant, derrière un week-end fermé
        ((-4, -3, -2, -1), 24, (), False),  # à minuit, la journée qui se clôt doit être là
        ((-3, -2, -1, 0), 24, (), True),
        ((-9, -3, -2, -1), 10, (), False),  # trou de cinq jours à l'intérieur de la fenêtre
        ((-8, -3, -2, -1), 10, (), True),  # quatre jours : indiscernable d'une longue fermeture
    ],
)
def test_the_daily_trend_must_be_current(
    daily: tuple[int, ...], now: int, closed: tuple[int, ...], enters: bool
) -> None:
    """Le marché fermé se reconnaît à l'absence de barres de décision ce jour-là, sans calendrier."""
    moment = MONDAY + H1 * now
    view = View(moment, {("TEST", "H1"): hourly_until(moment, closed), ("TEST", "D1"): daily_on(*daily)})
    assert bool(build_strategy(BREAKOUT, BACKTEST_CONTEXT).on_bar(view, Book())) is enters


def test_an_old_trend_without_proof_of_closure_is_refused() -> None:
    """Trop peu de barres de décision pour savoir si le marché était ouvert : pas d'entrée."""
    now = MONDAY + H1 * 15
    series: dict[tuple[str, Timeframe], Sequence[Bar]] = {("TEST", "D1"): daily_on(-6, -5, -4, -3)}
    for count, enters in ((24, False), (25, True)):
        view = View(now, {**series, ("TEST", "H1"): hourly_until(now, (-2, -1), count)})
        assert bool(build_strategy(BREAKOUT, BACKTEST_CONTEXT).on_bar(view, Book())) is enters


@pytest.mark.parametrize(
    ("friday", "monday", "refused"),
    [
        ((3, 12, 22), (3, 15, 22), {24, 25}),  # semaine ordinaire : refus dès que la barre du lundi aurait dû clore
        (
            (3, 26, 22),
            (3, 29, 21),
            {25},
        ),  # heure d'été : le lundi ouvre une heure plus tôt ; constat une heure plus tard
        ((10, 22, 21), (10, 25, 22), {23, 24, 25}),  # heure d'hiver : une heure de refus avant la vraie clôture
    ],
    ids=["ordinaire", "heure d'été", "heure d'hiver"],
)
def test_a_server_clock_change_costs_one_hour_at_most(
    friday: tuple[int, int, int], monday: tuple[int, int, int], refused: set[int]
) -> None:
    """Journées du serveur, en UTC : ouvertures de la barre du vendredi (présente) et du lundi (en cours) ; marché fermé
    entre les deux. Une cassure à chaque heure du lundi, la barre journalière du lundi n'arrivant jamais. Cette borne
    d'une heure ne vaut que si le marché ferme le week-end : coté en continu, il en perd deux (dimanche et lundi)."""
    last, start = (datetime(2026, *moment, tzinfo=UTC) for moment in (friday, monday))
    daily = [bar(last - DAY * (3 - i), c, c, c, c, timeframe="D1") for i, c in enumerate(("97", "98", "99", "100"))]
    before = [last - DAY + H1 * h for h in range(48)]
    strategy = build_strategy(BREAKOUT, BACKTEST_CONTEXT)
    found = set()
    for hour in range(1, 26):
        hourly = breaking_out([*before, *(start + H1 * h for h in range(hour))])
        view = View(start + H1 * hour, {("TEST", "H1"): hourly, ("TEST", "D1"): daily})
        if strategy.on_bar(view, Book()) == []:
            found.add(hour)
    assert found == refused


def test_a_missing_day_is_seen_from_a_single_bar_except_in_its_first_or_last_hour() -> None:
    """Dimanche sans barre journalière et avec une seule barre horaire. Aux bords, elle peut appartenir à la journée
    voisine décalée d'une heure : limite connue."""
    now = MONDAY + H1 * 10
    strategy = build_strategy(BREAKOUT, BACKTEST_CONTEXT)
    unseen = set()
    for hour in range(24):
        opens = [MONDAY - DAY * 2 + H1 * h for h in range(24)] + [MONDAY - DAY + H1 * hour]
        hourly = breaking_out(opens + [MONDAY + H1 * h for h in range(10)])
        view = View(now, {("TEST", "H1"): hourly, ("TEST", "D1"): daily_on(-5, -4, -3, -2)})
        if strategy.on_bar(view, Book()):
            unseen.add(hour)
    assert unseen == {0, 23}


def alternating(last: str) -> View:
    closes = ["99.00", "101.00"] * 5 + [last]  # moyenne 100, écart type 1
    return View(
        MONDAY + H1 * len(closes), {("TEST", "H1"): [bar(MONDAY + H1 * i, c, c, c, c) for i, c in enumerate(closes)]}
    )


REVERSION = specification(MEAN_REVERSION, lookback=10)


@pytest.mark.parametrize(
    ("last", "side", "stop", "target"),
    [("98.00", Side.BUY, "96.00", "100.00"), ("102.50", Side.SELL, "104.50", "100.00")],
)
def test_reversion_levels_target_the_mean(last: str, side: Side, stop: str, target: str) -> None:
    (intent,) = build_strategy(REVERSION, BACKTEST_CONTEXT).on_bar(alternating(last), Book())
    assert (intent.side, intent.stop_loss, intent.take_profit) == (side, D(stop), D(target))


def test_reversion_stays_out_inside_its_band_and_without_dispersion() -> None:
    strategy = build_strategy(REVERSION, BACKTEST_CONTEXT)
    assert strategy.on_bar(alternating("98.01"), Book()) == []
    flat = View(MONDAY + 11 * H1, {("TEST", "H1"): hours(("100.00", "100.00", "90.00", "90.00"))})
    assert deviation(flat.bars("TEST", "H1")[:-1]) == 0
    assert strategy.on_bar(flat, Book()) == []


def test_levels_keep_the_price_precision_when_the_close_has_no_trailing_zeros() -> None:
    bars = hours(("100.00", "100.60", "100.00", "100.50"))
    bars[-1] = bars[-1].model_copy(update={"close": D("101")})
    assert price_quantum(bars) == D("0.01")
    (intent,) = build_strategy(BREAKOUT, BACKTEST_CONTEXT).on_bar(breakout_view(bars, RISING), Book())
    assert intent.stop_loss == D("100.60")


# --- règle absolue 6 : ni ajout, ni taille, ni gestion ----------------------------------------------------------------


def test_no_entry_while_exposed() -> None:
    view = breakout_view(hours(UP), RISING)
    assert build_strategy(BREAKOUT, BACKTEST_CONTEXT).on_bar(view, Book(frozenset({"TEST"}))) == []


def test_a_missing_bar_never_replays_the_previous_decision() -> None:
    view = breakout_view(hours(UP), RISING)
    strategy = build_strategy(BREAKOUT, BACKTEST_CONTEXT)
    assert len(strategy.on_bar(view, Book())) == 1
    for late in (timedelta(minutes=15), H1):
        assert strategy.on_bar(View(view.now + late, view.series), Book()) == []


def component(name: str, role: Any = "EXIT", **changes: Any) -> StrategyComponent:
    return StrategyComponent(role=role, component_id=name, component_version="1.0.0", **changes)


BASE = TREND_BREAKOUT.components


@pytest.mark.parametrize(
    ("components", "reason"),
    [
        ((*BASE, component("martingale-size", "MANAGEMENT")), "martingale-size"),
        ((*BASE, component("grid-add", "ENTRY")), "grid-add"),
        ((*BASE, component("wider-stop", "MANAGEMENT")), "wider-stop"),
        (tuple(c for c in BASE if c.component_id != "range-stop"), "stop serveur"),
        (tuple(c for c in BASE if c.component_id != "range-target"), "objectif"),
        (tuple(c for c in BASE if c.role != "SIGNAL"), "signal"),
        ((*BASE, COMPONENTS["deviation-stop"]), "stop serveur"),
        ((*BASE, BASE[0]), "double"),
        ((BASE[0].model_copy(update={"component_version": "1.0.1"}), *BASE[1:]), "1.0.1"),
    ],
)
def test_the_guard_refuses_anything_outside_the_closed_list(
    components: tuple[StrategyComponent, ...], reason: str
) -> None:
    assert any(reason in refusal for refusal in composition_refusals(components))
    with pytest.raises(CompositionError, match=reason):
        build_strategy(BREAKOUT.model_copy(update={"components": components}), BACKTEST_CONTEXT)


def test_no_component_manages_a_position() -> None:
    assert {c.role for c in COMPONENTS.values()} == {"SIGNAL", "FILTER", "ENTRY", "EXIT"}
    assert all(composition_refusals(d.components) == [] for d in DEFINITIONS)


@pytest.mark.parametrize("definition", DEFINITIONS)
def test_a_registered_version_runs_only_if_the_code_still_means_the_same(definition: StrategyDefinition) -> None:
    spec = specification(definition)
    for changes in (
        {"entry_rules": "autre règle"},
        {"stop_rule": "stop plus loin"},
        {"family": "fresh-family"},
        {"parameter_space": spec.parameter_space[:-1]},
    ):
        with pytest.raises(CompositionError, match="diffère du code présent"):
            library_factory(spec.model_copy(update=changes))
    with pytest.raises(CompositionError, match="sans code exécutable"):
        library_factory(spec.model_copy(update={"strategy_id": "unknown"}))


def test_the_family_is_declared_and_a_signal_never_serves_two() -> None:
    families: dict[str, set[str]] = {}
    for definition in DEFINITIONS:
        assert specification(definition).family == definition.family
        for item in definition.components:
            if item.role == "SIGNAL":
                families.setdefault(item.component_id, set()).add(definition.family)
    assert families == {"channel-breakout": {"trend-breakout"}, "deviation-extension": {"mean-reversion"}}
    limit = dataclasses.replace(TREND_BREAKOUT, strategy_id="trend-breakout-limit")
    assert specification(limit).family == "trend-breakout"  # un nouveau nom n'ouvre pas une nouvelle famille


# --- contexte : provenance et mode ------------------------------------------------------------------------------------


def test_only_a_simulated_intent_accepts_bars_of_another_origin() -> None:
    simulated_bars = hours(UP)
    historical = [b.model_copy(update={"data_origin": DataOrigin.EXTERNAL_HISTORICAL}) for b in simulated_bars]
    check_origin(DataOrigin.SIMULATED, historical)
    check_origin(DataOrigin.EXTERNAL_HISTORICAL, historical)
    with pytest.raises(StrategyDataError, match="autre provenance"):
        check_origin(DataOrigin.EXTERNAL_HISTORICAL, [*historical, simulated_bars[0]])


def test_every_bar_read_goes_through_the_origin_check(monkeypatch: pytest.MonkeyPatch) -> None:
    checked: list[tuple[DataOrigin, Timeframe]] = []

    def spy(origin: DataOrigin, bars: Sequence[Bar]) -> None:
        checked.append((origin, bars[0].timeframe))

    monkeypatch.setattr(composition, "check_origin", spy)
    build_strategy(BREAKOUT, BACKTEST_CONTEXT).on_bar(breakout_view(hours(UP), RISING), Book())
    assert checked == [(DataOrigin.SIMULATED, "H1"), (DataOrigin.SIMULATED, "D1")]


def test_real_mode_and_incoherent_origins_are_refused() -> None:
    with pytest.raises(CompositionError, match="ADR 0026"):
        IntentContext("real-a", TradingMode.REAL, DataOrigin.XM_REAL)
    with pytest.raises(CompositionError, match="incohérente"):
        IntentContext("sim-a", TradingMode.DEMO, DataOrigin.EXTERNAL_HISTORICAL)


# --- même interface partout, déterminisme -----------------------------------------------------------------------------


@pytest.mark.parametrize("definition", DEFINITIONS)
def test_every_intent_has_its_stop_and_target_and_positions_never_stack(definition: StrategyDefinition) -> None:
    spec = specification(definition, timeframe="M15", lookback=10)
    bars = simulated(5)
    intents = decisions(bars, library_factory(spec)(0))
    assert len(intents) > 10
    for intent in intents:
        assert intent.take_profit is not None and intent.requested_risk_fraction is None
        assert (intent.stop_loss < intent.take_profit) == (intent.side is Side.BUY)
        assert (intent.mode, intent.data_origin) == (TradingMode.DEMO, DataOrigin.SIMULATED)
    strategy = library_factory(spec)(0)
    outcome = BacktestEngine(
        build_series(bars, strategy.timeframes),
        {SIM_SYMBOL: fx_parameters("sim-test")},
        execution_timeframe="M15",
        target_rule="ONE_TICK_THROUGH",
    ).run(strategy, scenario=REALISTIC, sizing=SizingPolicy(initial_capital=D(1000)))
    trades = sorted(outcome.trades, key=lambda t: t.opened_at)
    assert trades and all(a.closed_at <= b.opened_at for a, b in pairwise(trades))


@pytest.mark.parametrize("definition", DEFINITIONS)
@pytest.mark.parametrize("timeframe", ["M15", "H1"])
def test_trapped_future_changes_no_earlier_decision(definition: StrategyDefinition, timeframe: str) -> None:
    factory = library_factory(
        specification(definition, timeframe=timeframe, lookback=10, trend_lookback=3)
        if definition is TREND_BREAKOUT
        else specification(definition, timeframe=timeframe, lookback=10)
    )
    original = simulated(5)
    cut = original[900].open_time_utc
    trapped = original[:900] + [
        b.model_copy(update={"open": b.open * 2, "high": b.high * 2, "low": b.low * 2, "close": b.close * 2})
        for b in original[900:]
    ]
    replaced = original[:900] + [b for b in simulated(6) if b.open_time_utc >= cut]
    before = [comparable(i) for i in decisions(original, factory(0)) if i.created_at <= cut]
    assert before
    for variant in (trapped, replaced):
        assert [comparable(i) for i in decisions(variant, factory(0)) if i.created_at <= cut] == before


@pytest.mark.parametrize("definition", DEFINITIONS)
def test_the_same_bars_give_the_same_intents_outside_the_engine(definition: StrategyDefinition) -> None:
    """Base de la parité de l'incrément 4 : un autre appelant, un autre contexte décimal, les mêmes intentions."""
    spec = specification(definition, timeframe="M15", lookback=10)
    bars = simulated(5, 600)
    strategy = build_strategy(spec, BACKTEST_CONTEXT)
    series = build_series(bars, strategy.timeframes)
    quotes = BacktestEngine(
        series, {SIM_SYMBOL: fx_parameters("sim-test")}, execution_timeframe="M15", target_rule="ONE_TICK_THROUGH"
    ).quotes(REALISTIC)
    runs = []
    for precision in (34, 6):
        with localcontext(Context(prec=precision)):
            found: list[TradeIntent] = []
            for b in bars:
                now = b.open_time_utc + timedelta(minutes=15)
                found += strategy.on_bar(MarketView(series, now, quotes), Book())
            runs.append(found)
    assert runs[0] and runs[0] == runs[1]
    assert len({i.intent_id for i in runs[0]}) == len(runs[0])
    by_moment = {i.created_at: i for i in runs[0]}
    inside = decisions(bars, library_factory(spec)(2))
    assert inside and all(by_moment[i.created_at] == i for i in inside)


def test_the_reference_binds_parameters_and_code() -> None:
    first = build_strategy(BREAKOUT, BACKTEST_CONTEXT).ref
    other = build_strategy(specification(TREND_BREAKOUT, lookback=20, trend_lookback=3), BACKTEST_CONTEXT).ref
    assert first.config_sha256 != other.config_sha256 and first.artifact_sha256 == other.artifact_sha256
    assert build_strategy(REVERSION, BACKTEST_CONTEXT).ref.artifact_sha256 != first.artifact_sha256


# --- dépendances ------------------------------------------------------------------------------------------------------


def test_strategies_depend_on_the_core_only() -> None:
    """Le contrôle importera ce paquet : il ne doit rien tirer du laboratoire, ni lire horloge, hasard ou réseau."""
    root = Path(strategies_package.__file__).parent
    allowed = {
        "__future__",
        "abc",
        "collections",
        "dataclasses",
        "datetime",
        "decimal",
        "hashlib",
        "pathlib",
        "pydantic",
        "types",
        "typing",
        "uuid",
        "traderia.core",
    }
    for path in root.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
            if isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module or ""]
            for name in names:
                top = ".".join(name.split(".")[:2]) if name.startswith("traderia") else name.split(".")[0]
                assert top in allowed, f"{path.name} importe {name}"
            if isinstance(node, ast.Attribute):
                assert node.attr not in {"utcnow", "today"}, path.name
