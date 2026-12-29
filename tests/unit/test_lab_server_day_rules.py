"""Jour du serveur dans les backtests (``docs/lab/debut-de-journee-conception.md``, § 8, tests 2 à 5) : découpage des
journées, aucune lecture du futur aux changements d'heure, préenregistrement strict, résultats jamais confondus avec
ceux de la journée par défaut. Données SIMULATED ; aucune heure n'est celle de XM. Le test 1 et ses empreintes vivent
dans ``test_lab_server_day.py`` ; les règles propres à un historique XM, dans ``test_lab_backtest_xm.py``."""

from __future__ import annotations

import ast
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, get_args
from uuid import uuid4

import pytest
from pydantic import ValidationError

from tests.lab_backtest_support import CLOCK_START, H1, MONDAY, SIM_SYMBOL, D, bar, flat_bars, fx_parameters, parameters
from tests.unit import test_lab_backtest_runner as backtest
from tests.unit import test_lab_backtest_walkforward as walk_forward
from traderia.core.contracts import Bar, ExperimentResult
from traderia.core.contracts.lab import ExperimentSpec
from traderia.core.contracts.market import Timeframe
from traderia.lab.backtest import (
    ENGINE_VERSION,
    SERVER_DAY_ENGINE_VERSION,
    BacktestError,
    BacktestReport,
    BacktestRequest,
    BarSeries,
    BreakoutParameters,
    BreakoutWitness,
    MarketView,
    SizingPolicy,
    WalkForwardReport,
    aggregate,
    build_series,
    cost_assumptions_text,
)
from traderia.lab.backtest.costs import REALISTIC
from traderia.lab.backtest.engine import BacktestEngine
from traderia.lab.backtest.runner import run_config
from traderia.lab.data import generate_bars
from traderia.lab.data.simulated import SimulationParameters, VolatilityRegime
from traderia.lab.registry import (
    UTC_MIDNIGHT,
    DayStart,
    LabRegistryError,
    ServerDay,
    ServerDayError,
    registered_server_day,
    result_server_day,
)
from traderia.lab.registry.reproducibility import replay_check
from traderia.lab.validation import ValidationRuleError, correct_family, decide, decision_result, family_members
from traderia.storage.market import TIMEFRAMES

DAILY = BreakoutParameters(timeframe="M15", lookback=16, trend_timeframe="D1", trend_lookback=3, target_ranges=D(3))
SPRING = datetime(2026, 3, 29, 1, 0, tzinfo=UTC)
AUTUMN = datetime(2026, 10, 25, 1, 0, tzinfo=UTC)
ALWAYS = datetime(2020, 1, 1, tzinfo=UTC)
HOUR_22, HOUR_21 = 22 * 60, 21 * 60


def server_day(*starts: tuple[datetime, int], **changes: Any) -> ServerDay:
    values: dict[str, Any] = {
        "server_day_id": "test-day",
        "version": "1.0.0",
        "price_source": "sim-test",
        "starts": tuple(DayStart(since=since, utc_minute=minute) for since, minute in starts or ((ALWAYS, HOUR_21),)),
        "basis": "DECLARED_ASSUMPTION",
        "reference": "jour fictif des tests",
    }
    return ServerDay.model_validate({**values, **changes})


CHANGING = server_day((ALWAYS, HOUR_22), (SPRING, HOUR_21), (AUTUMN, HOUR_22))
"""Serveur fictif qui change d'heure : la journée dure 23 heures fin mars et 25 heures fin octobre."""


def around(moment: datetime, days: int = 4) -> list[Bar]:
    """Barres horaires sans interruption autour d'un changement d'heure (marché coté en continu)."""
    start = datetime(moment.year, moment.month, moment.day, tzinfo=UTC) - timedelta(days=days)
    return flat_bars(24 * 2 * days, start=start)


# --- découpage --------------------------------------------------------------------------------------------------------


def test_a_day_at_21_gives_five_daily_bars_a_week_and_no_sunday_stub() -> None:
    params = SimulationParameters(
        symbol=SIM_SYMBOL,
        timeframe="H1",
        start=MONDAY - 3 * H1,  # dimanche 21 h, réouverture
        bars=120 * 4,
        initial_price=D("1.10000"),
        digits=5,
        spread_points=12,
        regimes=(VolatilityRegime(label="calm", annual_volatility=0.06, mean_duration_bars=400),),
    )
    bars = BarSeries(generate_bars(params, seed=3))
    days = aggregate(bars, "D1", server_day()).bars
    assert len(days) == 20 and all(d.open_time_utc.hour == 21 for d in days)
    per_week = Counter((d.open_time_utc + 3 * H1).isocalendar().week for d in days)
    assert set(per_week.values()) == {5}
    stubs = [d for d in aggregate(bars, "D1").bars if d.open_time_utc.weekday() == 6]
    assert len(stubs) == 4  # à 0 h UTC, chaque dimanche soir fait une barre de trois heures


def test_shorter_timeframes_do_not_depend_on_the_server_day() -> None:
    quarter = [
        bar(MONDAY + timedelta(minutes=15 * i), "100", str(101 + i % 7), "99", "100", timeframe="M15")
        for i in range(400)
    ]
    for day in (server_day(), CHANGING):
        ours, default = (build_series(quarter, ("H1",), d) for d in (day, UTC_MIDNIGHT))
        assert {k: (s.bars, s.available) for k, s in ours.items()} == {
            k: (s.bars, s.available) for k, s in default.items()
        }


@pytest.mark.parametrize(
    ("change", "opened", "hours", "known"),
    [
        (SPRING, datetime(2026, 3, 28, 22, tzinfo=UTC), 23, datetime(2026, 3, 29, 22, tzinfo=UTC)),
        (AUTUMN, datetime(2026, 10, 24, 21, tzinfo=UTC), 25, datetime(2026, 10, 25, 22, tzinfo=UTC)),
    ],
)
def test_the_day_of_a_clock_change_is_known_at_the_later_of_the_two_instants(
    change: datetime, opened: datetime, hours: int, known: datetime
) -> None:
    """23 heures : connue après 24 heures, une heure de retard. 25 heures : connue à sa fin réelle, jamais avant."""
    series = aggregate(BarSeries(around(change)), "D1", CHANGING)
    (index,) = [i for i, b in enumerate(series.bars) if b.open_time_utc == opened]
    assert series.bars[index].tick_volume == 10 * hours
    assert series.available[index] == known == max(opened + timedelta(hours=24), opened + timedelta(hours=hours))
    assert series.bars[index + 1].open_time_utc == opened + timedelta(hours=hours)


@pytest.mark.parametrize("change", [SPRING, AUTUMN])
def test_a_trapped_future_never_shows_in_an_earlier_view(change: datetime) -> None:
    """À chaque heure, remplacer tout le futur par des prix absurdes ne change rien à ce que la stratégie peut lire."""
    bars = around(change)
    honest = build_series(bars, ("D1",), CHANGING)
    for index in range(1, len(bars)):
        now = bars[index].open_time_utc
        trapped = bars[:index] + [
            b.model_copy(update={"high": D(900), "low": D(1), "close": D(700), "tick_volume": 9999})
            for b in bars[index:]
        ]
        seen = MarketView(build_series(trapped, ("D1",), CHANGING), now)
        assert seen.bars("TEST", "D1") == MarketView(honest, now).bars("TEST", "D1"), now


def test_a_trapped_future_changes_no_earlier_decision() -> None:
    """Même piège à travers le moteur et une stratégie qui lit ``D1``, autour de la journée de 25 heures."""
    rising = [
        bar(b.open_time_utc, str(D(100) + i), str(D(101) + i), str(D(99) + i), str(D(100) + i) + ".5")
        for i, b in enumerate(around(AUTUMN, days=6))
    ]
    trend = BreakoutParameters(timeframe="H1", lookback=3, trend_timeframe="D1", trend_lookback=2)
    cut = next(i for i, b in enumerate(rising) if b.open_time_utc == datetime(2026, 10, 25, 21, tzinfo=UTC))
    trapped = rising[:cut] + [
        b.model_copy(update={"open": D(5), "high": D(6), "low": D(4), "close": D(5)}) for b in rising[cut:]
    ]

    def seen(bars: list[Bar]) -> list[tuple[datetime, tuple[Bar, ...]]]:
        found = []

        class Spy(BreakoutWitness):
            def on_bar(self, view: MarketView, book: Any) -> Any:
                found.append((view.now, view.bars("TEST", "D1")))
                return super().on_bar(view, book)

        engine = BacktestEngine(
            build_series(bars, ("D1",), CHANGING),
            {"TEST": parameters()},
            execution_timeframe="H1",
            target_rule="TOUCH",
        )
        outcome = engine.run(Spy(1, trend), scenario=REALISTIC, sizing=SizingPolicy())
        limit = rising[cut].open_time_utc
        assert [t for t in outcome.trades if t.opened_at < limit]  # le piège porte sur une stratégie qui agit
        return [item for item in found if item[0] <= limit]

    assert seen(rising) == seen(trapped)


@pytest.mark.parametrize(("minute", "change_hour", "hours"), [(HOUR_21, 21, 23), (23 * 60, 22, 25)])
def test_a_change_exactly_on_a_day_boundary_cuts_no_stub(minute: int, change_hour: int, hours: int) -> None:
    """Le changement tombe pile sur un début de journée, nouveau (21 h) ou ancien (22 h) : ni journée en trop, ni barre
    rangée dans la veille."""
    since = datetime(2026, 3, 29, change_hour, tzinfo=UTC)
    series = aggregate(BarSeries(around(since)), "D1", server_day((ALWAYS, HOUR_22), (since, minute)))
    opened = datetime(2026, 3, 28, 22, tzinfo=UTC)
    index = [b.open_time_utc for b in series.bars].index(opened)
    assert series.bars[index].tick_volume == 10 * hours
    assert series.bars[index + 1].open_time_utc == opened + timedelta(hours=hours)
    assert series.bars[index + 1].tick_volume == 240
    assert series.available[index] == opened + timedelta(hours=max(hours, 24))


def test_only_daily_bars_are_longer_than_an_hour() -> None:
    """Une unité plus longue qu'une heure dépend du jour du serveur. Seule ``D1`` le suit aujourd'hui : en ajouter une
    autre (``H4``, ``W1``) demande d'étendre ``aggregate`` avant de modifier ce test."""
    assert set(get_args(Timeframe)) == set(TIMEFRAMES)
    assert {name for name, step in TIMEFRAMES.items() if step > H1} == {"D1"}


def test_a_25_hour_day_is_not_reported_as_a_data_gap() -> None:
    """``gaps`` compte au pas fixe : sur la ``D1`` agrégée, la journée de 25 heures ressemble à un trou. Le moteur ne le
    lit que sur la série d'exécution."""
    series = build_series(around(AUTUMN), ("D1",), CHANGING)
    (false_gap,) = series["TEST", "D1"].gaps()
    assert (false_gap.resumes - false_gap.after, false_gap.missing_bars) == (H1, 0)
    trend = BreakoutParameters(timeframe="H1", lookback=3, trend_timeframe="D1", trend_lookback=2)
    engine = BacktestEngine(series, {"TEST": parameters()}, execution_timeframe="H1", target_rule="TOUCH")
    assert engine.run(BreakoutWitness(1, trend), scenario=REALISTIC, sizing=SizingPolicy()).gaps == ()


# --- l'objet ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("starts", "changes", "match"),
    [
        (((ALWAYS, 21 * 60 + 30),), {}, "multiple"),
        (((ALWAYS, 24 * 60),), {}, "less than"),
        (((SPRING, HOUR_22), (ALWAYS, HOUR_21)), {}, "ordre"),
        (((ALWAYS, HOUR_22), (SPRING, HOUR_22)), {}, "change rien"),
        (((ALWAYS, HOUR_22), (SPRING, 10 * 60)), {}, "23 à 25 heures"),
        # changement placé entre les deux débuts : il ferait une journée d'une heure
        (((ALWAYS, HOUR_21), (datetime(2026, 10, 25, 21, 30, tzinfo=UTC), HOUR_22)), {}, "23 à 25 heures"),
        (((ALWAYS, HOUR_21),), {"basis": "XM_MEASURED"}, "XM"),
        (((ALWAYS, HOUR_21),), {"server_day_id": "utc-midnight"}, "réservé"),
        (((ALWAYS, HOUR_21),), {"price_source": None}, "source de prix"),
    ],
)
def test_an_incoherent_server_day_is_refused(
    starts: tuple[tuple[datetime, int], ...], changes: dict[str, Any], match: str
) -> None:
    with pytest.raises(ValidationError, match=match):
        server_day(*starts, **changes)


def test_the_default_day_is_named_and_declared() -> None:
    assert (UTC_MIDNIGHT.server_day_id, UTC_MIDNIGHT.basis) == ("utc-midnight", "DECLARED_ASSUMPTION")
    assert UTC_MIDNIGHT.label == "utc-midnight"
    day = server_day()
    assert day.label == f"test-day@1.0.0:{day.sha256()}" and len(day.sha256()) == 64
    assert server_day((ALWAYS, HOUR_22)).label != day.label


# --- préenregistrement ------------------------------------------------------------------------------------------------

BASE = f"lab-instruments SIMFX=simfx-technical@1.0.0:{'a' * 64}"
OTHER = f"other-day@2.0.0:{'b' * 64}"


def test_the_suffix_is_written_only_for_another_day() -> None:
    instrument = fx_parameters("sim-test")
    default = cost_assumptions_text([instrument])
    assert cost_assumptions_text([instrument], UTC_MIDNIGHT) == default and "server-day" not in default
    day = server_day()
    text = cost_assumptions_text([instrument], day)
    assert text == f"{default} server-day {day.label}"
    assert registered_server_day(text) == day.label
    assert registered_server_day(default) == registered_server_day("") == "utc-midnight"


@pytest.mark.parametrize(
    "text",
    [
        f"{BASE} server-day",
        f"{BASE} server-day {OTHER} ",
        f"{BASE}  server-day {OTHER}",
        f"{BASE} server-day  {OTHER}",
        f"{BASE} server-day {OTHER} suite",
        f"{BASE} server-day {OTHER} server-day {OTHER}",
        f"server-day {OTHER} {BASE}",
        f"{BASE} Server-Day {OTHER}",
        f"{BASE} server-day: {OTHER}",
        f"{BASE} server-day={OTHER}",
        f"{BASE} server-day={OTHER} server-day {OTHER}",
        f"{BASE} server_day {OTHER}",
        f"{BASE} server-day {OTHER[:-1]}",
        f"{BASE} server-day {OTHER.upper()}",
        f"{BASE} server-day other-day:{'b' * 64}",
        f"{BASE} server-day utc-midnight",
        f"{BASE} server-day utc-midnight@1.0.0:{'b' * 64}",
        f"server-day {OTHER}",
    ],
)
def test_a_malformed_or_repeated_suffix_is_refused(text: str) -> None:
    with pytest.raises(ServerDayError, match="server-day"):
        registered_server_day(text)


class Lab(backtest.Lab):
    def day(self, **changes: Any) -> ServerDay:
        return server_day(**{"price_source": self.descriptor.price_source, **changes})

    def daily(self, day: ServerDay, text: str | None = None, **changes: Any) -> BacktestRequest:
        registered = cost_assumptions_text([self.instrument], day) if text is None else text
        values: dict[str, Any] = {
            "spec": self.spec(cost_assumptions=registered),
            "factory": lambda seed: BreakoutWitness(seed, DAILY),
            "strategy_config": DAILY.as_config(),
            "server_day": day,
        }
        return self.request(**{**values, **changes})


def test_only_the_registered_day_can_run(tmp_path: Path) -> None:
    lab = Lab(tmp_path, bars=400)
    day = lab.day()
    text, default = (cost_assumptions_text([lab.instrument], d) for d in (day, UTC_MIDNIGHT))
    unknown = f"{default} server-day unknown-day@1.0.0:{day.sha256()}"
    other_hash = f"{default} server-day test-day@1.0.0:{lab.day(version='1.0.1').sha256()}"
    for request, match in (
        (lab.daily(UTC_MIDNIGHT, text), "jour du serveur"),  # enregistré à 21 h, exécuté par défaut
        (lab.daily(day, default), "jour du serveur"),  # enregistré par défaut, exécuté à 21 h
        (lab.daily(day, unknown), "jour du serveur"),
        (lab.daily(day, other_hash), "jour du serveur"),
        (lab.daily(day, f"{text} server-day {day.label}"), "server-day"),
        (lab.daily(server_day(price_source="sim-elsewhere")), "source de prix"),
        (lab.daily(lab.day(starts=(DayStart(since=CLOCK_START, utc_minute=HOUR_21),))), "inconnu avant"),
        (lab.daily(day, execution_timeframe="D1"), "D1"),
    ):
        with pytest.raises((BacktestError, ServerDayError), match=match):
            lab.run(request)
    assert (lab.recorder.calls, lab.recorder.runs) == ([], [])  # refus avant tout effet


def test_a_changed_day_needs_its_own_preregistration(tmp_path: Path) -> None:
    """Un jour différent change l'empreinte de la spécification : c'est un autre essai de la famille."""
    lab = Lab(tmp_path, bars=400)
    ids: dict[str, Any] = {"experiment_id": uuid4()}
    digests = {
        lab.spec(cost_assumptions=cost_assumptions_text([lab.instrument], day), **ids).spec_sha256
        for day in (UTC_MIDNIGHT, lab.day(), lab.day(version="1.0.1"))
    }
    assert len(digests) == 3


def test_the_server_day_never_comes_from_a_strategy_or_a_variant() -> None:
    """Dans le laboratoire, les stratégies et l'agent, seuls ces modules nomment le jour du serveur. Une stratégie, un
    domaine de paramètres ou un générateur de variantes qui l'utiliserait ferait échouer ce test."""
    source = Path(aggregate.__code__.co_filename).parents[2]
    allowed = {
        "lab/registry/__init__.py",
        "lab/registry/server_day.py",
        "lab/registry/conclusions.py",
        "lab/validation/decision.py",
        "lab/backtest/__init__.py",
        "lab/backtest/feed.py",
        "lab/backtest/instruments.py",
        "lab/backtest/runner.py",
        "lab/backtest/walkforward.py",
        "lab/backtest/daily_export.py",  # export d'un jeu D1 SIMULATED, journée de la liste fermée de server_days
        # Comptes du contrôle à blanc : journées à la date de l'horloge du serveur, début à 0 h supposé, non mesuré.
        # Des nombres que la commande affiche ; ni stratégie ni variante ne les lit.
        "lab/backtest/day_counts.py",
        "lab/data/server_days.py",
        "lab/data/quality.py",
        "lab/data/recheck.py",
    }
    found = set()
    for path in (p for package in ("lab", "strategies", "agent") for p in (source / package).rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [getattr(node, key, None) for key in ("id", "attr", "arg", "name", "value")]
            text = " ".join(n for n in names if isinstance(n, str)).casefold().replace("-", "_")
            if "server_day" in text or "serverday" in text:
                found.add(path.relative_to(source).as_posix())
    assert found == allowed


# --- résultats jamais confondus ---------------------------------------------------------------------------------------


def backtests(root: Path) -> tuple[Lab, ServerDay, BacktestReport, BacktestReport]:
    lab = Lab(root)
    day = lab.day()
    return lab, day, lab.run(lab.daily(day)), lab.run(lab.daily(UTC_MIDNIGHT))


def test_a_backtest_on_another_day_says_so_and_differs(tmp_path: Path) -> None:
    _, day, ours, default = backtests(tmp_path)
    expected = {"server_day_id": "test-day", "version": "1.0.0", "sha256": day.sha256(), "basis": day.basis}
    written = ours.result.metrics["server_day"]
    assert isinstance(written, dict) and {k: written[k] for k in expected} == expected
    assert written["rollover_disagreements"] == [f"{SIM_SYMBOL} : swap à 1320, journée à 1260 (minutes UTC)"]
    assert ours.result.metrics["engine_version"] == SERVER_DAY_ENGINE_VERSION == "1.1.0"
    assert default.result.metrics["engine_version"] == ENGINE_VERSION == "1.0.0"
    assert "server_day" not in default.result.metrics
    assert (result_server_day(ours.result), result_server_day(default.result)) == (day.label, "utc-midnight")
    assert ours.outcomes["REALISTIC"].trades != default.outcomes["REALISTIC"].trades
    assert config(ours.result) != config(default.result)


def test_the_reproducibility_configuration_names_the_day(tmp_path: Path) -> None:
    lab = Lab(tmp_path, bars=400)
    day = lab.day()
    ours, default = (run_config(lab.daily(d), ALWAYS, SPRING) for d in (day, UTC_MIDNIGHT))
    assert (ours["server_day"], ours["engine_version"]) == (day.label, "1.1.0")
    assert "server_day" not in default and default["engine_version"] == "1.0.0"


def config(result: ExperimentResult) -> str:
    assert result.reproducibility is not None
    return result.reproducibility.config_sha256


class WalkLab(walk_forward.Lab):
    def walk(self, day: ServerDay, **changes: Any) -> tuple[ExperimentSpec, WalkForwardReport]:
        spec = self.spec(cost_assumptions=cost_assumptions_text([self.instrument], day), **changes)
        report = self.run(
            self.request(
                spec=spec,
                strategy_factory=lambda seed: BreakoutWitness(seed, DAILY),
                strategy_config=DAILY.as_config(),
                server_day=day,
            )
        )
        return spec, report


def relabel(result: ExperimentResult, **metrics: Any) -> ExperimentResult:
    kept = {key: value for key, value in {**result.metrics, **metrics}.items() if value is not None}
    return result.model_copy(update={"metrics": kept, "result_id": uuid4()})


def test_a_walk_forward_on_another_day_is_never_read_as_a_default_one(tmp_path: Path) -> None:
    lab = WalkLab(tmp_path)
    day = server_day(price_source=lab.descriptor.price_source)
    spec, ours = lab.walk(day)
    default_spec, default = lab.walk(UTC_MIDNIGHT)
    a, b = ours.result, default.result
    # les métriques le disent, et les trades diffèrent vraiment
    assert a.metrics["engine_version"] == "1.1.0" and result_server_day(a) == day.label
    assert "engine_version" not in b.metrics and result_server_day(b) == "utc-midnight"
    assert a.metrics["trades_sha256"] != b.metrics["trades_sha256"]
    # rejeu : deux spécifications différentes ne se comparent pas ; un résultat maquillé ne concorde pas
    with pytest.raises(LabRegistryError, match="spécification"):
        replay_check(b, a, check_id=uuid4(), checked_at=CLOCK_START)
    forged = relabel(a, server_day=None, engine_version=None)
    check = replay_check(a, forged, check_id=uuid4(), checked_at=CLOCK_START)
    assert not check.matched and [item.split(" : ")[0] for item in check.differences] == ["metrics"]
    # famille : chaque essai compte, avec son jour
    members = family_members([spec.experiment_id, default_spec.experiment_id], [a, b])
    assert [m.server_day for m in members] == [day.label, "utc-midnight"]
    family = correct_family(members, correction="BENJAMINI_HOCHBERG", alpha=0.05)
    assert family.family_size == 2
    # une même expérience n'a qu'un jour
    with pytest.raises(ValidationRuleError, match="jours du serveur différents"):
        family_members([spec.experiment_id], [a, forged])
    # décision : le résultat doit porter le jour préenregistré
    decision = decide(spec, family=family, sequential=None, market=None, bound=lab.bound)
    kept = decision_result(spec, decision, base=a, result_id=uuid4(), completed_at=CLOCK_START)
    assert result_server_day(kept) == day.label
    with pytest.raises(ValidationRuleError, match="jour du serveur"):
        decision_result(spec, decision, base=forged, result_id=uuid4(), completed_at=CLOCK_START)


@pytest.mark.parametrize(
    "metrics",
    [
        {"server_day": None},  # version 1.1.0 sans son jour
        {"server_day": "test-day"},
        {"server_day": {}},
        {"server_day": {"server_day_id": "utc-midnight", "version": "1.0.0", "sha256": "b" * 64}},
        {"server_day": {"server_day_id": "x-day", "version": "1.0.0", "sha256": "court"}},
        {"engine_version": "1.0.0"},  # un jour, avec la version du jour par défaut
        {"engine_version": None},
    ],
)
def test_an_incoherent_result_is_not_taken_for_a_default_one(tmp_path: Path, metrics: dict[str, Any]) -> None:
    lab = Lab(tmp_path)
    result = lab.run(lab.daily(lab.day())).result
    with pytest.raises(ServerDayError):
        result_server_day(relabel(result, **metrics))


def test_an_interrupted_run_keeps_its_day(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    day = lab.day()

    def broken(seed: int) -> BreakoutWitness:
        if lab.recorder.exposures:
            raise RuntimeError("panne fictive")
        return BreakoutWitness(seed, DAILY)

    with pytest.raises(RuntimeError, match="panne fictive"):
        lab.run(lab.daily(day, factory=broken))
    ((result, _),) = lab.recorder.results
    assert result.status == "ABORTED" and result_server_day(result) == day.label
