"""Générateur ``SIMULATED`` (``lab/data/simulated.py``) : paramètres du jeu du MVP (fiche v2 du chantier 3).

Condition C1 du chantier 2 : sans les nouveaux paramètres, aucune graine existante ne change. Les empreintes de
référence ci-dessous ont été prises sur ``main`` 730dad9, avant tout changement du générateur, sur des cas qui
reprennent ceux des tests existants."""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from traderia.core.contracts.lab import GeneratorSpec
from traderia.core.ports import FixedClock
from traderia.lab.data import DatasetCatalog
from traderia.lab.data.catalog import LabDataError
from traderia.lab.data.simulated import (
    _ADDED_IN_1_1_0,
    SimulationParameters,
    SpreadModel,
    VolatilityRegime,
    generate_bars,
    generate_simulated,
)

CALM_TREND = (
    VolatilityRegime(label="calm", annual_volatility=0.06, mean_duration_bars=400),
    VolatilityRegime(label="trend", annual_volatility=0.12, annual_drift=0.8, mean_duration_bars=300),
)

REFERENCE_CASES = {
    "m1-two-regimes-over-a-weekend": (
        SimulationParameters(
            symbol="SIMXAU",
            timeframe="M1",
            start=datetime(2025, 1, 10, 20, 0, tzinfo=UTC),
            bars=300,
            initial_price=Decimal("2000"),
            digits=2,
            spread_points=25,
            regimes=(
                VolatilityRegime(label="calm", annual_volatility=0.08, mean_duration_bars=50),
                VolatilityRegime(label="storm", annual_volatility=0.6, mean_duration_bars=50),
            ),
        ),
        7,
        300,
        "64d23c4d077c97f1c2605dbc7b8dfdbb223865921fd1bcf878e729345d636117",
    ),
    "m15-calm-and-trend": (
        SimulationParameters(
            symbol="SIMFX",
            timeframe="M15",
            start=datetime(2025, 1, 6, tzinfo=UTC),
            bars=3000,
            initial_price=Decimal("1.10000"),
            digits=5,
            spread_points=12,
            regimes=CALM_TREND,
        ),
        7,
        3000,
        "e5e909d0edd0ba3a3dd1adc180ca15c0c022ed813866d8df7082612fe612afdb",
    ),
    "h1-one-regime-from-sunday-reopening": (
        SimulationParameters(
            symbol="SIMFX",
            timeframe="H1",
            start=datetime(2025, 1, 5, 21, tzinfo=UTC),
            bars=480,
            initial_price=Decimal("1.10000"),
            digits=5,
            spread_points=12,
            regimes=(VolatilityRegime(label="calm", annual_volatility=0.06, mean_duration_bars=400),),
        ),
        3,
        480,
        "e60dd1b33b230919cec79a5e6c52b2eacefe69f75da4ac0cc1c59415758145e8",
    ),
    "h1-without-weekend-closure": (
        SimulationParameters(
            symbol="SIMFX",
            timeframe="H1",
            start=datetime(2025, 1, 6, tzinfo=UTC),
            bars=400,
            initial_price=Decimal("1.10000"),
            digits=5,
            spread_points=12,
            regimes=CALM_TREND,
            weekend_closure=False,
        ),
        11,
        400,
        "0f20d0b09e0885917e5566927b8c8df9cf543552b0cf1a1b7c51a3700aa00de2",
    ),
}


@pytest.mark.parametrize("case", sorted(REFERENCE_CASES))
def test_existing_seeds_are_unchanged(case: str) -> None:
    """C1 : mêmes paramètres et même graine, mêmes barres qu'avant les paramètres du jeu du MVP, champ par champ."""
    params, seed, count, expected = REFERENCE_CASES[case]
    bars = generate_bars(params, seed=seed)
    assert len(bars) == count
    assert hashlib.sha256("\n".join(bar.model_dump_json() for bar in bars).encode()).hexdigest() == expected


def test_the_generator_version_is_1_1_0(tmp_path: Path) -> None:
    """C5 : les paramètres du jeu du MVP (spread, session, trous) font la version 1.1.0 du générateur, portée par le
    descripteur d'un jeu généré ; les barres des graines existantes ne changent pas (C1)."""
    params, seed, _, _ = REFERENCE_CASES["h1-one-regime-from-sunday-reopening"]
    descriptor, _ = generate_simulated(
        DatasetCatalog(tmp_path / "catalog"),
        params,
        seed=seed,
        dataset_id="sim-generator-version",
        version="1.0.0",
        title="Barres H1 simulées",
        clock=FixedClock(datetime(2026, 12, 20, 12, tzinfo=UTC)),
    )
    assert descriptor.generator is not None and descriptor.generator.generator_version == "1.1.0"
    assert descriptor.adapter_version == "1.1.0"


# --- C2 : modèle de spread -----------------------------------------------------------------------------------------

# ``GeneratorSpec.parameters`` du cas « m15-calm-and-trend », pris sur ``main`` 730dad9 avant tout changement.
MAIN_PARAMETERS = {
    "bars": 3000,
    "digits": 5,
    "initial_price": "1.10000",
    "regimes": [
        {"annual_drift": 0.0, "annual_volatility": 0.06, "label": "calm", "mean_duration_bars": 400},
        {"annual_drift": 0.8, "annual_volatility": 0.12, "label": "trend", "mean_duration_bars": 300},
    ],
    "spread_points": 12,
    "start": "2025-01-06T00:00:00Z",
    "symbol": "SIMFX",
    "tick_volume": 60,
    "timeframe": "M15",
    "weekend_closure": True,
}
SPREAD = SpreadModel(
    base_points=8, jitter_points=6, spike_low_points=25, spike_high_points=60, spike_probability=0.01, min_points=1
)


def with_spread_model(params: SimulationParameters, model: SpreadModel = SPREAD) -> SimulationParameters:
    return params.model_copy(update={"spread_points": None, "spread_model": model})


def spec_of(tmp_path: Path, params: SimulationParameters, seed: int) -> GeneratorSpec:
    descriptor, _ = generate_simulated(
        DatasetCatalog(tmp_path / "catalog"),
        SimulationParameters.model_validate(params.model_dump()),
        seed=seed,
        dataset_id="sim-generator-spec",
        version="1.0.0",
        title="Barres simulées",
        clock=FixedClock(datetime(2026, 12, 20, 12, tzinfo=UTC)),
    )
    assert descriptor.generator is not None
    return descriptor.generator


def test_the_spec_of_existing_parameters_is_unchanged(tmp_path: Path) -> None:
    """Sans les nouveaux champs, ``GeneratorSpec.parameters`` est celui de ``main``, clé pour clé."""
    params, seed, _, _ = REFERENCE_CASES["m15-calm-and-trend"]
    assert spec_of(tmp_path, params, seed).parameters == MAIN_PARAMETERS


@pytest.mark.parametrize("spread", [False, True], ids=["existing", "spread-model"])
def test_the_spec_round_trips_to_the_same_parameters(tmp_path: Path, spread: bool) -> None:
    """La régénération à l'import repose sur cette égalité : une clé absente redonne le défaut, donc les mêmes
    barres."""
    params, seed, _, _ = REFERENCE_CASES["m15-calm-and-trend"]
    params = with_spread_model(params) if spread else params
    back = SimulationParameters.model_validate(spec_of(tmp_path, params, seed).parameters)
    assert back == params
    assert generate_bars(back, seed=seed) == generate_bars(params, seed=seed)


def test_a_new_field_appears_in_the_spec_only_when_it_departs_from_its_default(tmp_path: Path) -> None:
    params, seed, _, _ = REFERENCE_CASES["m15-calm-and-trend"]
    assert "spread_model" in spec_of(tmp_path / "set", with_spread_model(params), seed).parameters
    explicit = SimulationParameters.model_validate({**params.model_dump(), "spread_model": None})
    assert "spread_model" not in spec_of(tmp_path / "default", explicit, seed).parameters


def test_the_spread_model_draws_in_its_own_stream() -> None:
    """Le spread tire dans un flux dérivé de la graine, jamais dans celui des prix et des régimes : mêmes prix,
    même graine, avec ou sans modèle de spread ; et le tirage est déterministe."""
    params, seed, _, _ = REFERENCE_CASES["m15-calm-and-trend"]
    flat = generate_bars(params, seed=seed)
    modelled = generate_bars(with_spread_model(params), seed=seed)
    assert [(b.open, b.high, b.low, b.close) for b in modelled] == [(b.open, b.high, b.low, b.close) for b in flat]
    assert modelled == generate_bars(with_spread_model(params), seed=seed)
    assert [b.spread_points for b in modelled] != [
        b.spread_points for b in generate_bars(with_spread_model(params), seed=seed + 1)
    ]


def test_the_spread_model_is_never_zero_and_spikes_at_its_rate() -> None:
    """Hors pointe, base + 0..jitter ; en pointe, spike_low..spike_high ; jamais sous min_points."""
    params, seed, _, _ = REFERENCE_CASES["m15-calm-and-trend"]
    long = with_spread_model(params.model_copy(update={"bars": 20_000}))
    spreads = [b.spread_points for b in generate_bars(long, seed=seed)]
    assert min(spreads) >= 1
    spikes = [s for s in spreads if s >= 25]
    assert all(8 <= s <= 14 for s in spreads if s < 25)
    assert all(25 <= s <= 60 for s in spikes)
    assert 120 <= len(spikes) <= 280  # 20 000 barres à 1 % : environ 200
    floor = SpreadModel(
        base_points=0, jitter_points=0, spike_low_points=1, spike_high_points=1, spike_probability=0.0, min_points=1
    )
    assert {b.spread_points for b in generate_bars(with_spread_model(params, floor), seed=seed)} == {1}


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"spread_model": SPREAD}, id="both-spread-sources"),
        pytest.param({"spread_points": None}, id="no-spread-source"),
    ],
)
def test_spread_points_and_the_spread_model_are_exclusive(changes: dict[str, object]) -> None:
    params, _, _, _ = REFERENCE_CASES["m15-calm-and-trend"]
    with pytest.raises(ValidationError, match="spread"):
        SimulationParameters.model_validate({**params.model_dump(), **changes})


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"min_points": 0}, id="zero-floor"),
        pytest.param({"spike_low_points": 61}, id="spike-bounds-reversed"),
        pytest.param({"spike_probability": 1.5}, id="probability-above-one"),
    ],
)
def test_a_spread_model_is_validated(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SpreadModel.model_validate({**SPREAD.model_dump(), **changes})


# --- C3 : session de New York ----------------------------------------------------------------------------------------

NEW_YORK = ZoneInfo("America/New_York")
SERVER_OFFSET_FROM_NEW_YORK = timedelta(hours=7)  # heure du serveur = heure de New York + 7 (H1)
# Semaines des changements d'heure de 2024 : États-Unis le 10 mars et le 3 novembre, Europe le 31 mars et le 27 octobre
# (les semaines d'écart entre les deux sont comprises).
SESSION_WINDOWS = (datetime(2024, 3, 4, tzinfo=UTC), datetime(2024, 10, 14, tzinfo=UTC))


def session_bars(start: datetime, *, session: str = "new_york_17") -> list[datetime]:
    params, _, _, _ = REFERENCE_CASES["m15-calm-and-trend"]
    shifted = SimulationParameters.model_validate(
        {**params.model_dump(), "start": start, "bars": 6 * 480, "session": session}
    )
    return [bar.open_time_utc for bar in generate_bars(shifted, seed=7)]


def server_wall_clock(moment: datetime) -> datetime:
    return moment.astimezone(NEW_YORK) + SERVER_OFFSET_FROM_NEW_YORK


@pytest.mark.parametrize("start", SESSION_WINDOWS, ids=["spring-2024", "autumn-2024"])
def test_the_new_york_session_closes_and_opens_at_the_server_midnight(start: datetime) -> None:
    """En heure du serveur (New York + 7), été, hiver et semaines d'écart compris : aucune barre le samedi ni le
    dimanche, dernière barre du vendredi à 23:45 (H-IMPORT-04), ouverture du lundi à 00:00 (K2)."""
    server = [server_wall_clock(moment) for moment in session_bars(start)]
    assert {moment.weekday() for moment in server} <= {0, 1, 2, 3, 4}
    fridays = {moment.date() for moment in server if moment.weekday() == 4}
    mondays = {moment.date() for moment in server if moment.weekday() == 0} - {server[0].date()}
    assert len(fridays) >= 5 and len(mondays) >= 5
    for day in fridays:
        assert max(m for m in server if m.date() == day).time() == time(23, 45)
    for day in mondays:
        assert min(m for m in server if m.date() == day).time() == time(0, 0)


def test_the_new_york_session_follows_new_york_summer_time_in_utc() -> None:
    """La dernière barre du vendredi est à 20:45 UTC en heure d'été de New York, à 21:45 UTC en heure d'hiver."""
    last: dict[date, datetime] = {}
    for start in SESSION_WINDOWS:
        for moment in session_bars(start):
            if moment.astimezone(NEW_YORK).weekday() == 4:
                last[moment.date()] = max(last.get(moment.date(), moment), moment)
    assert last[date(2024, 3, 8)].time() == time(21, 45)  # New York en heure d'hiver
    assert last[date(2024, 3, 15)].time() == time(20, 45)  # New York en heure d'été, Europe encore en hiver
    assert last[date(2024, 11, 1)].time() == time(20, 45)  # Europe en hiver, New York encore en été
    assert last[date(2024, 11, 8)].time() == time(21, 45)


def test_the_default_session_keeps_the_utc_closure() -> None:
    """Sans ``session``, la fermeture reste celle de 1.0.0 : vendredi 21 h UTC, dimanche 21 h UTC (épinglage C1)."""
    params, _, _, _ = REFERENCE_CASES["m15-calm-and-trend"]
    assert params.session == "utc_21"
    assert session_bars(SESSION_WINDOWS[0], session="utc_21") == session_bars(SESSION_WINDOWS[0], session="utc_21")
    assert all(
        not (moment.weekday() == 4 and moment.hour >= 21)
        for moment in session_bars(SESSION_WINDOWS[0], session="utc_21")
    )


def test_an_unknown_session_is_refused() -> None:
    params, _, _, _ = REFERENCE_CASES["m15-calm-and-trend"]
    with pytest.raises(ValidationError):
        SimulationParameters.model_validate({**params.model_dump(), "session": "london_16"})


def test_the_session_enters_the_spec_only_when_it_departs_from_its_default(tmp_path: Path) -> None:
    params, seed, _, _ = REFERENCE_CASES["m15-calm-and-trend"]
    new_york = SimulationParameters.model_validate({**params.model_dump(), "session": "new_york_17"})
    spec = spec_of(tmp_path / "set", new_york, seed)
    assert spec.parameters["session"] == "new_york_17"
    assert SimulationParameters.model_validate(spec.parameters) == new_york
    explicit = SimulationParameters.model_validate({**params.model_dump(), "session": "utc_21"})
    assert spec_of(tmp_path / "default", explicit, seed).parameters == MAIN_PARAMETERS


def test_fields_added_since_1_0_0_are_exactly_the_listed_ones() -> None:
    """Cohérence de ``_ADDED_IN_1_1_0`` : chaque nom est un champ réel, et chaque champ ajouté depuis 1.0.0 (main
    730dad9, les clés de ``MAIN_PARAMETERS``) y figure ; sinon la spec d'un jeu ancien changerait sans qu'on le voie."""
    assert set(_ADDED_IN_1_1_0) <= set(SimulationParameters.model_fields)
    assert set(SimulationParameters.model_fields) - set(MAIN_PARAMETERS) == set(_ADDED_IN_1_1_0)
    assert "session" in _ADDED_IN_1_1_0


# --- C4 : trous de données ------------------------------------------------------------------------------------------

GAP_ONE = {"start": datetime(2025, 1, 7, 10, tzinfo=UTC), "end": datetime(2025, 1, 7, 12, tzinfo=UTC)}  # 8 barres M15
GAP_TWO = {"start": datetime(2025, 1, 8, 13, tzinfo=UTC), "end": datetime(2025, 1, 8, 13, 45, tzinfo=UTC)}  # 3 barres


def with_gaps(params: SimulationParameters, *gaps: dict[str, datetime]) -> SimulationParameters:
    return SimulationParameters.model_validate({**params.model_dump(), "gaps": list(gaps)})


def in_gaps(moment: datetime) -> bool:
    return any(gap["start"] <= moment < gap["end"] for gap in (GAP_ONE, GAP_TWO))


@pytest.mark.parametrize("spread", [False, True], ids=["fixed-spread", "spread-model"])
def test_gap_bars_are_removed_after_generation(spread: bool) -> None:
    """Les barres des trous sont retirées **après** la génération : les autres sont celles de la même graine sans trou,
    barre pour barre, spread compris (il ne dépend que du rang). Le chemin de prix reste continu."""
    params, seed, count, _ = REFERENCE_CASES["m15-calm-and-trend"]
    params = with_spread_model(params) if spread else params
    full = generate_bars(params, seed=seed)
    gapped = generate_bars(with_gaps(params, GAP_ONE, GAP_TWO), seed=seed)
    removed = [bar for bar in full if in_gaps(bar.open_time_utc)]
    assert len(removed) == 11
    assert len(gapped) == count - 11
    assert gapped == [bar for bar in full if not in_gaps(bar.open_time_utc)]


def test_a_gap_leaves_a_jump_at_the_resumption() -> None:
    """Le prix continue pendant le trou : la première barre après lui n'ouvre pas à la clôture de la dernière avant."""
    params, seed, _, _ = REFERENCE_CASES["m15-calm-and-trend"]
    gapped = generate_bars(with_gaps(params, GAP_ONE), seed=seed)
    after = next(i for i, bar in enumerate(gapped) if bar.open_time_utc >= GAP_ONE["end"])
    assert gapped[after - 1].open_time_utc < GAP_ONE["start"]
    assert gapped[after].open != gapped[after - 1].close


def test_adjacent_gaps_are_allowed() -> None:
    params, seed, count, _ = REFERENCE_CASES["m15-calm-and-trend"]
    first = {"start": GAP_ONE["start"], "end": GAP_ONE["end"]}
    second = {"start": GAP_ONE["end"], "end": datetime(2025, 1, 7, 13, tzinfo=UTC)}
    assert len(generate_bars(with_gaps(params, first, second), seed=seed)) == count - 12


@pytest.mark.parametrize(
    "gaps",
    [
        pytest.param(
            [{"start": datetime(2025, 1, 7, 12, tzinfo=UTC), "end": datetime(2025, 1, 7, 10, tzinfo=UTC)}],
            id="end-before-start",
        ),
        pytest.param(
            [{"start": datetime(2025, 1, 7, 10, tzinfo=UTC), "end": datetime(2025, 1, 7, 10, tzinfo=UTC)}], id="empty"
        ),
        pytest.param(
            [{"start": datetime(2025, 1, 7, 10, 5, tzinfo=UTC), "end": datetime(2025, 1, 7, 12, tzinfo=UTC)}],
            id="start-not-aligned-on-the-unit",
        ),
        pytest.param(
            [{"start": datetime(2025, 1, 7, 10, tzinfo=UTC), "end": datetime(2025, 1, 7, 12, 5, tzinfo=UTC)}],
            id="end-not-aligned-on-the-unit",
        ),
        pytest.param(
            [
                {
                    "start": datetime.fromisoformat("2025-01-07T10:00:00"),
                    "end": datetime.fromisoformat("2025-01-07T12:00:00"),
                }
            ],
            id="no-time-zone",
        ),
        pytest.param(
            [
                {"start": datetime(2025, 1, 7, 10, tzinfo=timezone(timedelta(hours=2))), "end": GAP_ONE["end"]},
            ],
            id="not-utc",
        ),
        pytest.param([GAP_TWO, GAP_ONE], id="unsorted"),
        pytest.param(
            [GAP_ONE, {"start": datetime(2025, 1, 7, 11, tzinfo=UTC), "end": datetime(2025, 1, 7, 13, tzinfo=UTC)}],
            id="overlapping",
        ),
    ],
)
def test_malformed_gaps_are_refused(gaps: list[dict[str, datetime]]) -> None:
    params, _, _, _ = REFERENCE_CASES["m15-calm-and-trend"]
    with pytest.raises(ValidationError, match="trou"):
        with_gaps(params, *gaps)


def test_the_gaps_enter_the_spec_only_when_set(tmp_path: Path) -> None:
    params, seed, _, _ = REFERENCE_CASES["m15-calm-and-trend"]
    gapped = with_gaps(params, GAP_ONE, GAP_TWO)
    spec = spec_of(tmp_path / "set", gapped, seed)
    assert spec.parameters["gaps"] == [
        {"start": "2025-01-07T10:00:00Z", "end": "2025-01-07T12:00:00Z"},
        {"start": "2025-01-08T13:00:00Z", "end": "2025-01-08T13:45:00Z"},
    ]
    assert SimulationParameters.model_validate(spec.parameters) == gapped
    assert spec_of(tmp_path / "none", with_gaps(params), seed).parameters == MAIN_PARAMETERS


def test_the_gaps_field_is_listed_as_added_in_1_1_0() -> None:
    assert "gaps" in _ADDED_IN_1_1_0


@pytest.mark.parametrize("timeframe", ["M1", "M5", "M15", "H1"])
def test_the_new_york_session_is_allowed_up_to_h1(timeframe: str) -> None:
    params, _, _, _ = REFERENCE_CASES["m15-calm-and-trend"]
    allowed = SimulationParameters.model_validate(
        {**params.model_dump(), "timeframe": timeframe, "session": "new_york_17"}
    )
    assert allowed.session == "new_york_17"


def test_the_new_york_session_is_refused_above_h1() -> None:
    """Au-dessus de H1, les barres resteraient alignées sur l'époque UTC et non sur le minuit du serveur : refus typé
    (validateur), jamais un assert. Le D1 de la session ``utc_21`` reste permis."""
    params, _, _, _ = REFERENCE_CASES["m15-calm-and-trend"]
    with pytest.raises(ValidationError, match="new_york_17"):
        SimulationParameters.model_validate({**params.model_dump(), "timeframe": "D1", "session": "new_york_17"})
    daily = SimulationParameters.model_validate({**params.model_dump(), "timeframe": "D1"})
    assert daily.session == "utc_21"


# --- C4 : un trou doit couvrir des barres générées -------------------------------------------------------------------


@pytest.mark.parametrize(
    "gap",
    [
        pytest.param(
            {"start": datetime(2025, 6, 2, 10, tzinfo=UTC), "end": datetime(2025, 6, 2, 12, tzinfo=UTC)},
            id="after-the-last-bar",
        ),
        pytest.param(
            {"start": datetime(2024, 12, 20, 10, tzinfo=UTC), "end": datetime(2024, 12, 20, 12, tzinfo=UTC)},
            id="before-the-first-bar",
        ),
        pytest.param(
            {"start": datetime(2025, 1, 11, 10, tzinfo=UTC), "end": datetime(2025, 1, 11, 12, tzinfo=UTC)},
            id="inside-the-weekend-closure",
        ),
    ],
)
def test_a_gap_covering_no_generated_bar_is_refused(gap: dict[str, datetime]) -> None:
    """Sinon la fiche décrirait un trou qui n'existe pas dans les données : refus typé, avant le retrait."""
    params, seed, _, _ = REFERENCE_CASES["m15-calm-and-trend"]
    with pytest.raises(LabDataError, match="trou sans barre"):
        generate_bars(with_gaps(params, gap), seed=seed)


def test_a_gap_across_the_weekend_closure_counts_only_its_generated_bars() -> None:
    """Du vendredi 20 h au dimanche 22 h UTC : quatre barres avant la fermeture, quatre après la réouverture."""
    params, seed, count, _ = REFERENCE_CASES["m15-calm-and-trend"]
    across = {"start": datetime(2025, 1, 10, 20, tzinfo=UTC), "end": datetime(2025, 1, 12, 22, tzinfo=UTC)}
    assert len(generate_bars(with_gaps(params, across), seed=seed)) == count - 8


def test_gaps_removing_every_bar_are_refused() -> None:
    """Sinon l'écriture du jeu échouerait plus loin sur une ``IndexError`` non typée."""
    params, seed, _, _ = REFERENCE_CASES["m15-calm-and-trend"]
    everything = {"start": datetime(2025, 1, 1, tzinfo=UTC), "end": datetime(2026, 1, 1, tzinfo=UTC)}
    with pytest.raises(LabDataError, match="aucune barre ne reste"):
        generate_bars(with_gaps(params, everything), seed=seed)
