"""Jeu ``SIMULATED`` passé, rejoué à l'heure réelle : ``ShiftedBars`` (barres closes, pour la stratégie) et
``SimulatedQuotes`` (cotations dans la barre, pour le seul courtier factice). Le décalage est un nombre entier de
semaines ; le jeu ne change pas. Le trajet dans la barre est une convention inventée : il démontre le fonctionnement,
jamais un résultat."""

from __future__ import annotations

import ast
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from traderia.core.contracts import Bar, DataOrigin
from traderia.core.contracts.market import Timeframe
from traderia.core.ports import FixedClock
from traderia.lab.data import DatasetCatalog, generate_simulated
from traderia.lab.data.simulated import GapWindow, SimulationParameters, VolatilityRegime
from traderia.storage.dataset_bars import DatasetBars, DatasetBarsError
from traderia.storage.shifted_bars import ShiftedBars, ShiftError
from traderia.storage.simulated_quotes import QUOTE_SECONDS, QuoteSourceError, SimulatedQuotes

pytestmark = pytest.mark.unit

SRC = Path(__file__).resolve().parents[2] / "src" / "traderia"
WEEKS = 156
SHIFT = timedelta(weeks=WEEKS)
M15 = timedelta(minutes=15)
START = datetime(2023, 12, 17, 22, tzinfo=UTC)  # réouverture du dimanche, 17 h à New York en hiver
GAP = datetime(2023, 12, 27, 10, tzinfo=UTC)
WEDNESDAY = datetime(2026, 12, 23, 12, tzinfo=UTC)  # lit le mercredi 27/12/2023 à midi
POINT = Decimal("0.00001")
POINTS = {"EURUSD": POINT}


@pytest.fixture(scope="module")
def dataset(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Presque trois semaines de barres M15 avec un trou d'une heure, en séance de New York."""
    catalog = DatasetCatalog(tmp_path_factory.mktemp("shifted"))
    parameters = SimulationParameters(
        symbol="EURUSD",
        timeframe="M15",
        start=START,
        bars=1300,
        initial_price=Decimal("1.05000"),
        digits=5,
        spread_points=9,
        regimes=(VolatilityRegime(label="calm", annual_volatility=0.08, mean_duration_bars=500),),
        session="new_york_17",
        gaps=(GapWindow(start=GAP, end=GAP + timedelta(hours=1)),),
    )
    generate_simulated(
        catalog,
        parameters,
        seed=7,
        dataset_id="sim-shifted",
        version="1.0.0",
        title="Jeu fictif",
        clock=FixedClock(datetime(2026, 12, 21, tzinfo=UTC)),
    )
    return catalog.version_dir("sim-shifted", "1.0.0")


def source(dataset: Path) -> DatasetBars:
    return DatasetBars({"M15": dataset}, FixedClock(WEDNESDAY))


def quotes(dataset: Path) -> SimulatedQuotes:
    return SimulatedQuotes(source(dataset), WEEKS, timeframe="M15", points=POINTS)


def real_bar(dataset: Path, opened: datetime) -> Bar:
    """Barre du jeu lue à l'heure réelle ``opened``."""
    (bar,) = source(dataset).closed_bars("EURUSD", "M15", until=opened - SHIFT + M15, count=1)
    assert bar.open_time_utc == opened - SHIFT
    return bar


# --- barres décalées --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("weeks", [0, -1, -156])
def test_a_null_or_negative_shift_is_refused(dataset: Path, weeks: int) -> None:
    with pytest.raises(ShiftError, match="semaines"):
        ShiftedBars(source(dataset), weeks)
    with pytest.raises(ShiftError, match="semaines"):
        SimulatedQuotes(source(dataset), weeks, timeframe="M15", points=POINTS)


def test_a_shifted_bar_changes_nothing_but_its_opening_time(dataset: Path) -> None:
    shifted = ShiftedBars(source(dataset), WEEKS).closed_bars("EURUSD", "M15", until=WEDNESDAY, count=20)
    original = source(dataset).closed_bars("EURUSD", "M15", until=WEDNESDAY - SHIFT, count=20)
    assert len(shifted) == 20
    assert shifted == tuple(b.model_copy(update={"open_time_utc": b.open_time_utc + SHIFT}) for b in original)
    assert [b.open_time_utc.weekday() for b in shifted] == [b.open_time_utc.weekday() for b in original]


def test_only_bars_closed_at_the_real_time_are_returned(dataset: Path) -> None:
    bars = ShiftedBars(source(dataset), WEEKS)
    assert bars.data_origin is DataOrigin.SIMULATED
    for until in (WEDNESDAY, WEDNESDAY + M15 - timedelta(microseconds=1), WEDNESDAY + M15):
        last = bars.closed_bars("EURUSD", "M15", until=until, count=1)[-1]
        assert last.open_time_utc + M15 <= until < last.open_time_utc + 2 * M15


def test_two_readers_of_the_same_dataset_agree(dataset: Path) -> None:
    first, second = (ShiftedBars(source(dataset), WEEKS) for _ in range(2))
    assert first.closed_bars("EURUSD", "M15", until=WEDNESDAY, count=50) == second.closed_bars(
        "EURUSD", "M15", until=WEDNESDAY, count=50
    )
    window = (WEDNESDAY, WEDNESDAY + 3 * M15)
    assert quotes(dataset).quotes("EURUSD", *window) == quotes(dataset).quotes("EURUSD", *window)


def test_the_market_is_open_on_the_three_days_of_the_demonstration(dataset: Path) -> None:
    """Aucun jour férié dans le jeu : les 23, 24 et 25/12/2026 lisent les 27, 28 et 29/12/2023."""
    bars = ShiftedBars(source(dataset), WEEKS)
    for day in (23, 24, 25):
        noon = datetime(2026, 12, day, 12, tzinfo=UTC)
        assert bars.closed_bars("EURUSD", "M15", until=noon, count=1)[-1].open_time_utc == noon - M15
        assert quotes(dataset).quotes("EURUSD", noon, noon + timedelta(seconds=10))


def test_the_clock_changes_of_the_two_years_differ_for_two_weeks() -> None:
    """Limite écrite : ces jours-là, la séance du jeu a une heure d'écart avec celle de la date réelle."""
    zone = ZoneInfo("America/New_York")
    noon = datetime(2026, 12, 21, 12, tzinfo=UTC)
    days = [noon + timedelta(days=i) for i in range(370)]
    differing = [
        d.date().isoformat() for d in days if d.astimezone(zone).utcoffset() != (d - SHIFT).astimezone(zone).utcoffset()
    ]
    assert len(differing) == 14
    assert (differing[0], differing[6], differing[7], differing[-1]) == (
        "2027-03-07",
        "2027-03-13",
        "2027-10-31",
        "2027-11-06",
    )


# --- cotations dans la barre ------------------------------------------------------------------------------------------


def one_bar(dataset: Path, opened: datetime) -> list[tuple[datetime, Decimal, Decimal]]:
    """Toutes les cotations de la barre ouverte à ``opened``."""
    before = timedelta(microseconds=1)
    return list(quotes(dataset).quotes("EURUSD", opened - before, opened + M15 - before))


def test_quotes_are_two_seconds_apart_inside_the_window(dataset: Path) -> None:
    step = QUOTE_SECONDS
    assert step == 2
    found = quotes(dataset).quotes("EURUSD", WEDNESDAY, WEDNESDAY + timedelta(seconds=7))
    assert [t for t, _, _ in found] == [WEDNESDAY + timedelta(seconds=s) for s in (2, 4, 6)]  # after < t <= until
    assert quotes(dataset).quotes("EURUSD", WEDNESDAY, WEDNESDAY) == ()


def test_consecutive_windows_give_each_quote_once(dataset: Path) -> None:
    end = WEDNESDAY + 2 * M15
    cuts = [WEDNESDAY + timedelta(seconds=s) for s in range(0, 1800, 7)] + [end]
    source_of_quotes = quotes(dataset)
    pieces = [q for after, until in pairwise(cuts) for q in source_of_quotes.quotes("EURUSD", after, until)]
    assert tuple(pieces) == source_of_quotes.quotes("EURUSD", WEDNESDAY, end)
    assert len(pieces) == 900


def test_the_path_stays_in_the_bar_and_touches_its_four_prices(dataset: Path) -> None:
    for index in range(40):
        opened = WEDNESDAY + index * M15
        bar = real_bar(dataset, opened)
        path = one_bar(dataset, opened)
        bids = [bid for _, bid, _ in path]
        assert len(path) == 450 and path[0][0] == opened
        assert (bids[0], bids[-1], min(bids), max(bids)) == (bar.open, bar.close, bar.low, bar.high)
        assert all(bid % POINT == 0 for bid in bids)
        first, second = bids.index(bar.low), bids.index(bar.high)
        if bar.open not in (bar.low, bar.high) and bar.close not in (bar.low, bar.high):
            assert (first < second) is (bar.close >= bar.open)  # montante ou neutre : le bas d'abord


def test_the_ask_carries_the_spread_of_the_bar(dataset: Path) -> None:
    spread = real_bar(dataset, WEDNESDAY).spread_points * POINT
    assert spread > 0
    assert all(bid > 0 and ask == bid + spread for _, bid, ask in one_bar(dataset, WEDNESDAY))


def test_a_closed_market_has_no_quote_and_never_an_old_one(dataset: Path) -> None:
    saturday = datetime(2026, 12, 26, 12, tzinfo=UTC)
    assert quotes(dataset).quotes("EURUSD", saturday, saturday + timedelta(hours=1)) == ()
    friday = datetime(2026, 12, 25, 22, tzinfo=UTC)
    reopening = datetime(2026, 12, 27, 22, tzinfo=UTC)
    weekend = quotes(dataset).quotes("EURUSD", friday - timedelta(seconds=1), reopening)
    assert [t for t, _, _ in weekend] == [reopening]  # la fermeture entière, sans erreur, puis la réouverture
    around = quotes(dataset).quotes("EURUSD", friday - timedelta(minutes=1), friday + timedelta(hours=3))
    assert around and max(t for t, _, _ in around) < friday  # la dernière cotation garde son instant


def test_a_hole_in_an_open_market_is_an_error_never_a_closure(dataset: Path) -> None:
    hole = GAP + SHIFT
    with pytest.raises(QuoteSourceError, match="trou"):
        quotes(dataset).quotes("EURUSD", hole + timedelta(minutes=20), hole + timedelta(minutes=21))
    with pytest.raises(QuoteSourceError, match="trou"):
        quotes(dataset).quotes("EURUSD", hole - timedelta(seconds=10), hole + timedelta(seconds=10))


@pytest.mark.parametrize("moment", [START + SHIFT - timedelta(hours=1), datetime(2027, 6, 2, 12, tzinfo=UTC)])
def test_outside_the_dataset_is_an_error(dataset: Path, moment: datetime) -> None:
    with pytest.raises(QuoteSourceError, match="hors du jeu"):
        quotes(dataset).quotes("EURUSD", moment, moment + timedelta(seconds=10))


def test_an_unknown_symbol_a_missing_point_or_a_local_time_is_refused(dataset: Path) -> None:
    with pytest.raises(QuoteSourceError, match="GBPUSD"):
        quotes(dataset).quotes("GBPUSD", WEDNESDAY, WEDNESDAY + M15)
    with pytest.raises(QuoteSourceError, match="point"):
        SimulatedQuotes(source(dataset), WEEKS, timeframe="M15", points={"EURUSD": Decimal(0)})
    with pytest.raises(QuoteSourceError, match="UTC"):
        quotes(dataset).quotes("EURUSD", WEDNESDAY.replace(tzinfo=None), WEDNESDAY + M15)
    with pytest.raises(QuoteSourceError, match="après"):
        quotes(dataset).quotes("EURUSD", WEDNESDAY + M15, WEDNESDAY)


def test_neither_the_strategies_nor_their_root_can_read_the_quotes() -> None:
    """Une cotation dans la barre annonce sa suite : lue par la stratégie, ce serait une lecture du futur."""
    files = [p for name in ("strategies", "strategy_runtime") for p in (SRC / name).rglob("*.py")]
    assert files
    for path in files:
        names = {
            part
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
            if isinstance(node, ast.Import | ast.ImportFrom)
            for part in [getattr(node, "module", None) or "", *(alias.name for alias in node.names)]
        }
        assert not any("simulated_quotes" in name or "SimulatedQuotes" in name for name in names), path.name


# --- même jeu des deux côtés ------------------------------------------------------------------------------------------


def test_the_dataset_of_the_configuration_is_the_one_opened(dataset: Path) -> None:
    timeframe: Timeframe = "M15"
    descriptor = (dataset / "dataset.json").read_text(encoding="utf-8")
    content = descriptor.split('"content_sha256": "')[1][:64]
    DatasetBars({timeframe: dataset}, FixedClock(WEDNESDAY), content={timeframe: content})
    with pytest.raises(DatasetBarsError, match="empreinte"):
        DatasetBars({timeframe: dataset}, FixedClock(WEDNESDAY), content={timeframe: "0" * 64})
    with pytest.raises(DatasetBarsError, match="empreinte"):
        DatasetBars({timeframe: dataset}, FixedClock(WEDNESDAY), content={})
