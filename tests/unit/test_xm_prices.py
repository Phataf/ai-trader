"""Le prix d'un symbole pour le service XM (``traderia.runtime.xm_prices`` ; ADR 0058, § 8).

- Chaque erreur du terminal est rangée : « pas de prix », et une fermeture part au prix de la position, ou panne.
- Une lecture qui fait tomber la session met ce symbole en pause, et tous à partir de deux : au plus deux coupures par
  dix minutes, sur les cinq permises.
- La lecture n'attend pas le quota plus de deux secondes, et rien d'autre n'est dans son bloc.
- Une seule ligne critique : aucun prix lisible depuis dix minutes, marché ouvert. Sa fin est un prix relu.

``FakeBroker`` et doublures seulement ; cela ne dit rien de XM.
"""

from __future__ import annotations

import ast
from collections.abc import MutableMapping
from contextlib import suppress
from datetime import UTC, datetime
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest
from structlog.testing import capture_logs

import traderia
from tests.mt5_support import FakeTime
from traderia.control_service.xm_prices_watch import PricePausedError
from traderia.core.contracts import DataOrigin, TradingMode
from traderia.core.ports import BrokerDisconnectedError, BrokerError, BrokerSymbolError, BrokerTick
from traderia.mt5.errors import ErrorKind, Mt5Error, Mt5LastError, NotVerifiedError
from traderia.mt5.quota_patience import BRIEF, QuotaBusyError, QuotaPatience
from traderia.mt5.timestamps import TimestampConvention, TimestampNormalizer
from traderia.mt5.undated_prices import PriceReader, ReadPrice
from traderia.runtime.xm_prices import GuardedPrices, XmPrices

pytestmark = pytest.mark.unit

ACCOUNT = "sim-s01"
EUR, GBP = "EURUSD", "GBPUSD"
RAW = int(datetime(2027, 1, 4, 10, 0, tzinfo=UTC).timestamp()) * 1000
NOTHING = ReadPrice()
PASSING = Mt5LastError.RES_E_INTERNAL_FAIL_TIMEOUT
LASTING = Mt5LastError.RES_E_NOT_FOUND
PRICE_PAUSE_SECONDS = 600  # écrites ici, jamais lues dans le module : un nombre changé là-bas doit rougir ici
LASTING_SECONDS = 600


class Bench:
    """Le terminal, le quota et l'horloge sont tenus à la main ; le lecteur et la patience sont les vrais."""

    data_origin = DataOrigin.SIMULATED

    def __init__(self, convention: TimestampConvention = TimestampConvention.UTC) -> None:
        self.time = FakeTime()
        self.asked: list[tuple[str, float]] = []
        self.failures: dict[str, Exception] = {}
        self.quota_wait = 0.0
        self.bid, self.ask = Decimal("1.10000"), Decimal("1.10010")
        self.marker = RAW
        self.flags = 0
        self.closed: set[str] = set()  # marchés fermés à coup sûr
        self.patience = QuotaPatience(self.time.sleep)
        self.guard = GuardedPrices(self, account_ref=ACCOUNT, brief=self.patience.brief, monotonic=self.time.monotonic)
        self.prices = XmPrices(
            PriceReader(
                self.guard,
                account_ref=ACCOUNT,
                mode=TradingMode.DEMO,
                normalizer=TimestampNormalizer(ACCOUNT, convention),
                monotonic=self.time.monotonic,
                max_age_seconds=5,
            ),
            account_ref=ACCOUNT,
            market_closed=lambda symbol: symbol in self.closed,
            monotonic=self.time.monotonic,
        )

    def last_tick(self, symbol: str) -> BrokerTick:
        if self.quota_wait:
            self.patience(self.quota_wait)  # ce que fait le limiteur avant l'appel
        self.asked.append((symbol, self.time.now))
        if symbol in self.failures:
            raise self.failures[symbol]
        return BrokerTick(time_msc=self.marker, bid=self.bid, ask=self.ask, flags=self.flags)


def failing(code: Mt5LastError) -> Mt5Error:
    return Mt5Error("symbol_info_tick", code)


@pytest.fixture
def bench() -> Bench:
    return Bench()


def told(logs: list[MutableMapping[str, Any]]) -> list[tuple[str, str]]:
    return [(log["event"], log["log_level"]) for log in logs if log["event"].startswith("price_pause.")]


# --- un prix ----------------------------------------------------------------------------------------------------------


def test_a_dated_price_is_given_as_it_is(bench: Bench) -> None:
    tick = bench.prices.read(EUR).tick
    assert tick is not None and (tick.symbol, tick.bid, tick.ask) == (EUR, bench.bid, bench.ask)


def test_a_price_whose_hour_is_refused_is_given_without_it() -> None:
    price = Bench(TimestampConvention.SERVER_LOCAL).prices.read(EUR)
    assert price.tick is None and price.undated is not None and price.undated.unchanged_seconds is None


# --- pas de prix, ou panne --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "error", [BrokerSymbolError("aucun prix"), failing(LASTING), QuotaBusyError("quota occupé")], ids=repr
)
def test_a_symbol_without_a_price_is_not_a_failure(bench: Bench, error: Exception) -> None:
    bench.failures[EUR] = error
    with capture_logs() as logs:
        assert bench.prices.read(EUR) == NOTHING
        assert bench.prices.read(EUR) == NOTHING
    assert len(bench.asked) == 2 and not bench.guard.paused(EUR) and told(logs) == []  # redemandé à chaque passage


@pytest.mark.parametrize(
    ("bid", "ask"), [("0", "1.1"), ("-1", "1.1"), ("1.2", "1.1"), ("NaN", "1.1"), ("1.1", "NaN"), ("1.1", "Infinity")]
)
@pytest.mark.parametrize("convention", list(TimestampConvention))
def test_an_impossible_price_is_no_price(convention: TimestampConvention, bid: str, ask: str) -> None:
    bench = Bench(convention)
    bench.bid, bench.ask = Decimal(bid), Decimal(ask)
    assert bench.prices.read(EUR) == NOTHING


@pytest.mark.parametrize("marker", [0, -1])
@pytest.mark.parametrize("convention", list(TimestampConvention))
def test_a_price_without_an_hour_is_no_price(convention: TimestampConvention, marker: int) -> None:
    """L'adaptateur le refuse déjà ; ici, il ne devient jamais une panne qui retiendrait une fermeture."""
    bench = Bench(convention)
    bench.marker = marker
    assert bench.prices.read(EUR) == NOTHING


def test_a_price_the_contract_refuses_is_no_price_and_is_told_once(bench: Bench) -> None:
    bench.flags = -1
    with capture_logs() as logs:
        assert [bench.prices.read(EUR) for _ in range(3)] == [NOTHING] * 3
        bench.flags = 0
        assert bench.prices.read(EUR).tick is not None
        bench.flags = -1
        bench.prices.read(EUR)
    assert [(log["event"], log["log_level"]) for log in logs] == [("xm_prices.unusable", "warning")] * 2


@pytest.mark.parametrize(
    "error",
    [BrokerDisconnectedError("coupure"), NotVerifiedError("compte"), BrokerError("autre"), RuntimeError("imprévue")],
    ids=repr,
)
def test_any_other_error_goes_up_unchanged_and_starts_no_pause(bench: Bench, error: Exception) -> None:
    bench.failures[EUR] = error
    with pytest.raises(type(error)) as raised:
        bench.prices.read(EUR)
    assert raised.value is error and not bench.guard.paused(EUR)


@pytest.mark.parametrize("code", list(Mt5LastError))
def test_every_code_of_the_terminal_is_sorted_by_its_kind(bench: Bench, code: Mt5LastError) -> None:
    """La règle suit le classement du connecteur : un code reclassé la suit aussi."""
    error = bench.failures[EUR] = failing(code)
    if error.kind is ErrorKind.PERMANENT:
        assert bench.prices.read(EUR) == NOTHING and not bench.guard.paused(EUR)
        return
    with pytest.raises(Mt5Error):
        bench.prices.read(EUR)
    assert bench.guard.paused(EUR)


# --- la pause ---------------------------------------------------------------------------------------------------------


def test_a_reading_that_drops_the_session_pauses_this_symbol_only(bench: Bench) -> None:
    bench.failures[EUR] = failing(PASSING)
    with capture_logs() as logs, pytest.raises(Mt5Error):
        bench.prices.read(EUR)
    assert told(logs) == [("price_pause.started", "warning")]
    (said,) = logs
    assert {key: said[key] for key in ("account_ref", "symbol", "all_symbols", "pause_seconds", "code")} == {
        "account_ref": ACCOUNT,
        "symbol": EUR,
        "all_symbols": False,
        "pause_seconds": PRICE_PAUSE_SECONDS,
        "code": int(PASSING),
    }
    assert bench.prices.read(EUR) == NOTHING
    assert bench.prices.read(GBP).tick is not None
    assert [symbol for symbol, _ in bench.asked] == [EUR, GBP]


def test_nobody_else_reads_a_paused_price(bench: Bench) -> None:
    """La sonde de l'heure lit par la même garde : elle ne ferait pas tomber la session à la place des sorties."""
    bench.failures[EUR] = failing(PASSING)
    for _ in range(2):
        with pytest.raises((Mt5Error, PricePausedError)):
            bench.guard.last_tick(EUR)
    assert len(bench.asked) == 1


@pytest.mark.parametrize(("waited", "paused"), [(PRICE_PAUSE_SECONDS - 0.001, True), (PRICE_PAUSE_SECONDS, False)])
def test_the_pause_lasts_exactly_its_time(bench: Bench, waited: float, paused: bool) -> None:
    bench.failures[EUR] = failing(PASSING)
    with pytest.raises(Mt5Error):
        bench.prices.read(EUR)
    bench.failures.clear()
    bench.time.now += waited
    with capture_logs() as logs:
        assert (bench.prices.read(EUR) == NOTHING) is paused
        bench.prices.read(EUR)
    assert told(logs) == ([] if paused else [("price_pause.ended", "info")])  # dite une seule fois


def test_asking_whether_a_price_is_paused_does_not_read_it(bench: Bench) -> None:
    assert not bench.guard.paused(EUR)
    assert bench.asked == []


def test_a_price_that_always_drops_the_session_costs_one_cut_per_pause(bench: Bench) -> None:
    """Trente minutes, une demande toutes les deux secondes : la limite des reconnexions n'est jamais approchée."""
    bench.failures[EUR] = failing(PASSING)
    cuts: list[float] = []
    served = 0
    start = bench.time.now
    while bench.time.now - start < 3 * PRICE_PAUSE_SECONDS:
        try:
            assert bench.prices.read(EUR) == NOTHING
            served += 1
        except Mt5Error:
            cuts.append(bench.time.now)
        bench.time.now += 2
    assert [at for _, at in bench.asked] == cuts and len(cuts) == 3
    assert all(later - earlier >= PRICE_PAUSE_SECONDS for earlier, later in pairwise(cuts))
    assert served == 3 * PRICE_PAUSE_SECONDS // 2 - len(cuts)


def test_a_second_paused_symbol_pauses_every_price(bench: Bench) -> None:
    for symbol in (EUR, GBP):
        assert not bench.guard.paused("USDJPY")
        bench.failures[symbol] = failing(PASSING)
        with pytest.raises(Mt5Error):
            bench.prices.read(symbol)
    assert bench.guard.paused("USDJPY") and bench.prices.read("USDJPY") == NOTHING
    bench.time.now += PRICE_PAUSE_SECONDS
    assert bench.prices.read("USDJPY").tick is not None


def test_six_symbols_that_drop_the_session_cost_two_cuts_per_pause(bench: Bench) -> None:
    """Trente minutes, six symboles demandés toutes les deux secondes."""
    symbols = [f"SYM{number}" for number in range(6)]
    bench.failures = {symbol: failing(PASSING) for symbol in symbols}
    cuts: list[float] = []
    start = bench.time.now
    while bench.time.now - start < 3 * PRICE_PAUSE_SECONDS:
        for symbol in symbols:
            try:
                assert bench.prices.read(symbol) == NOTHING
            except Mt5Error:
                cuts.append(bench.time.now)
        bench.time.now += 2
    assert [at for _, at in bench.asked] == cuts and len(cuts) == 6
    assert all(sum(at <= cut < at + PRICE_PAUSE_SECONDS for cut in cuts) <= 2 for at in cuts)


# --- ce qui se dit au propriétaire ------------------------------------------------------------------------------------

EVERY = 2  # secondes entre deux demandes
LASTING_LINE = ("xm_prices.lasting", "critical", EUR)
BACK_LINE = ("xm_prices.back", "warning", EUR)


def asked_for(bench: Bench, seconds: int) -> list[tuple[str, str, str]]:
    """Le même prix demandé toutes les deux secondes ; ce qui s'est dit, hors des lignes ordinaires."""
    with capture_logs() as logs:
        for _ in range(seconds // EVERY):
            with suppress(Mt5Error):
                bench.prices.read(EUR)
            bench.time.now += EVERY
    names = {"xm_prices.lasting", "xm_prices.back"}
    return [
        (log["event"], log["log_level"], log["symbol"])
        for log in logs
        if log["event"] in names or log["log_level"] == "critical"
    ]


def test_one_failure_alone_is_never_critical(bench: Bench) -> None:
    bench.failures[EUR] = failing(PASSING)
    assert asked_for(bench, EVERY) == []
    bench.failures.clear()
    assert asked_for(bench, 2 * PRICE_PAUSE_SECONDS) == []


def test_the_end_of_a_pause_is_not_the_end_of_the_trouble(bench: Bench) -> None:
    """Sinon le propriétaire lirait « en pause », puis « terminé », toutes les dix minutes."""
    bench.failures[EUR] = failing(PASSING)
    assert asked_for(bench, LASTING_SECONDS) == []
    assert asked_for(bench, 600) == [LASTING_LINE] * 2  # à dix minutes, puis cinq minutes après
    bench.failures.clear()
    assert asked_for(bench, 600) == [BACK_LINE]


@pytest.mark.parametrize("error", [BrokerSymbolError("aucun prix"), failing(LASTING), None], ids=repr)
def test_every_way_of_having_no_price_ends_up_being_told(bench: Bench, error: Exception | None) -> None:
    """``None`` : un prix que le contrat refuse."""
    if error is None:
        bench.flags = -1
    else:
        bench.failures[EUR] = error
    assert asked_for(bench, LASTING_SECONDS) == []
    assert asked_for(bench, EVERY) == [LASTING_LINE]


def test_no_price_readable_at_all_is_told_at_once(bench: Bench) -> None:
    for symbol in (GBP, "USDJPY"):
        bench.failures[symbol] = failing(PASSING)
        with pytest.raises(Mt5Error):
            bench.prices.read(symbol)
    assert asked_for(bench, EVERY) == [LASTING_LINE]


def test_a_closed_market_never_counts(bench: Bench) -> None:
    """Un week-end sans prix ne dit rien ; dix minutes après l'ouverture, si."""
    bench.closed.add(EUR)
    bench.failures[EUR] = BrokerSymbolError("aucun prix")
    assert asked_for(bench, 3 * LASTING_SECONDS) == []
    bench.closed.clear()
    assert asked_for(bench, LASTING_SECONDS) == []
    assert asked_for(bench, EVERY) == [LASTING_LINE]


def test_two_failures_far_apart_are_not_a_duration(bench: Bench) -> None:
    """Un prix ne se demande qu'au besoin : entre deux demandes, personne ne sait s'il manquait."""
    bench.failures[EUR] = BrokerSymbolError("aucun prix")
    assert asked_for(bench, EVERY) == []
    bench.time.now += 3 * LASTING_SECONDS
    assert asked_for(bench, LASTING_SECONDS) == []
    assert asked_for(bench, EVERY) == [LASTING_LINE]


def test_a_busy_quota_says_nothing_about_the_price(bench: Bench) -> None:
    bench.quota_wait = BRIEF.total_seconds() + 0.1
    assert asked_for(bench, 2 * LASTING_SECONDS) == []


# --- l'heure du plus récent prix --------------------------------------------------------------------------------------


def test_the_newest_hour_is_the_one_of_the_prices_already_read(bench: Bench) -> None:
    assert bench.guard.newest_msc is None
    for symbol, marker in ((EUR, RAW + 2000), (GBP, RAW + 1000)):
        bench.marker = marker
        bench.prices.read(symbol)
    assert bench.guard.newest_msc == RAW + 2000
    assert len(bench.asked) == 2  # la demander ne lit rien


def test_a_wrong_hour_leaves_with_the_next_price_of_its_symbol(bench: Bench) -> None:
    for marker in (RAW + 86_400_000, RAW + 1000):
        bench.marker = marker
        bench.guard.last_tick(EUR)
    assert bench.guard.newest_msc == RAW + 1000


def test_a_refused_price_does_not_change_the_newest_hour(bench: Bench) -> None:
    bench.prices.read(EUR)
    bench.marker, bench.bid = RAW + 1000, Decimal(0)
    assert bench.prices.read(EUR) == NOTHING
    bench.failures[EUR] = BrokerSymbolError("aucun prix")
    assert bench.prices.read(EUR) == NOTHING
    assert bench.guard.newest_msc == RAW


# --- le quota ---------------------------------------------------------------------------------------------------------


def test_a_busy_quota_gives_the_hand_back_without_sleeping(bench: Bench) -> None:
    bench.quota_wait = BRIEF.total_seconds() + 0.1
    assert bench.prices.read(EUR) == NOTHING
    assert bench.time.sleeps == [] and bench.asked == []
    assert not bench.guard.paused(EUR)  # occupé n'est pas en panne : redemandé au passage suivant


def test_a_short_wait_is_accepted(bench: Bench) -> None:
    bench.quota_wait = BRIEF.total_seconds()
    assert bench.prices.read(EUR).tick is not None


@pytest.mark.parametrize("error", [None, failing(PASSING), BrokerDisconnectedError("coupure")], ids=repr)
def test_the_block_is_closed_after_the_reading_whatever_happens(bench: Bench, error: Exception | None) -> None:
    """Un envoi qui suit attend sa place comme avant : aucun bloc ne reste ouvert."""
    if error is not None:
        bench.failures[EUR] = error
        with pytest.raises(BrokerError):
            bench.prices.read(EUR)
    else:
        bench.prices.read(EUR)
    bench.patience(60)
    assert bench.time.sleeps == [60]


# --- un seul lecteur --------------------------------------------------------------------------------------------------


def test_no_other_piece_of_the_service_asks_for_a_price() -> None:
    package = Path(traderia.__file__).parent
    pieces = [*(package / "runtime").glob("xm_*.py"), *(package / "control_service").glob("xm_*.py")]
    asking = {
        piece.name
        for piece in pieces
        for node in ast.walk(ast.parse(piece.read_text(encoding="utf-8")))
        if isinstance(node, ast.Attribute) and node.attr == "last_tick"
    }
    assert asking == {"xm_prices.py", "xm_facts.py"}  # les faits d'une entrée passent par ``GuardedPrices``
