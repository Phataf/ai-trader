"""Photographie du compte du service XM (ADR 0058, § 8) : entière ou rien, à sa cadence, sans jamais demander un prix.

Le courtier factice est le vrai ; la base est remplacée par une liste. Que le rôle d'exécution puisse écrire cette
ligne, et lui seul, se prouve sur PostgreSQL.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy.exc import OperationalError
from structlog.testing import capture_logs

from tests.fake_broker_support import FX, START, fx_symbol
from tests.simulation_support import SESSION, session_account
from traderia.core.contracts import AccountSnapshot, DataOrigin, Side, TradingMode
from traderia.core.contracts.base import ContractModel
from traderia.core.ports import (
    BrokerAccountInfo,
    BrokerDisconnectedError,
    BrokerError,
    BrokerPosition,
    BrokerTick,
    FixedClock,
    SecretValue,
)
from traderia.core.provenance import EnvironmentKind
from traderia.mt5.account_reads import AccountChangedError, AccountReads
from traderia.mt5.attested_positions import UnprovenReadingError
from traderia.mt5.fake_broker import FakeAccount, FakeBroker
from traderia.mt5.quota_patience import QuotaBusyError
from traderia.mt5.timestamps import ClockError, TimestampConvention, TimestampNormalizer
from traderia.runtime.xm_scope import open_development
from traderia.runtime.xm_snapshots import XmSnapshots
from traderia.storage.db.disposable import DisposableFacts

pytestmark = pytest.mark.unit

ACCOUNT = session_account()
STOP = Decimal("1.05000")
REFUSED = "xm_snapshots.refused"
OUT_OF_CALENDAR = (253_402_300_800_000, 10**18)  # premier instant de l'an 10000, puis bien au-delà
LATE = "SNAPSHOT_LATE"
PERIOD_SECONDS = 60  # écrites ici, jamais lues dans le module : un nombre changé là-bas doit rougir ici
RETRY_SECONDS = 10
LATE_SECONDS = 120
AGAIN = 300


class Store:
    def __init__(self) -> None:
        self.written: list[AccountSnapshot] = []
        self.error: Exception | None = None

    def put(self, model: ContractModel) -> object:
        if self.error is not None:
            raise self.error
        assert isinstance(model, AccountSnapshot)
        self.written.append(model)
        return None


class Hours(TimestampNormalizer):
    """La vraie conversion, sauf pour une heure brute que l'essai désigne."""

    refused: int | None = None

    def to_utc_msc(self, raw_msc: int) -> datetime:
        if raw_msc == self.refused:
            raise ClockError("texte-du-compte")
        return super().to_utc_msc(raw_msc)


class Desk:
    def __init__(self) -> None:
        self.clock = FixedClock(START)
        self.seconds = 1000.0
        self.broker = FakeBroker(
            clock=self.clock,
            account=FakeAccount(login=ACCOUNT.login, server=ACCOUNT.server, balance=Decimal(1000)),
            symbols=(fx_symbol(),),
        )
        self.broker.connect(ACCOUNT.login, ACCOUNT.server, SecretValue("factice"))
        self.newest: int | None = self.quote("1.10000").time_msc
        self.store = Store()
        self.hours = Hours(SESSION, TimestampConvention.UTC)
        self.passed: tuple[BrokerPosition, ...] | None = ()
        self.reading = False  # dans le bloc bref
        self.busy = False  # le quota refuse le bloc
        self.not_empty: list[int] = []  # à chaque appel, combien de photographies étaient écrites
        self.closed = False  # aucun marché ouvert, à coup sûr
        self.snapshots = self.photographer(lease=lambda: 7)

    @contextmanager
    def brief(self) -> Iterator[None]:
        if self.busy:
            raise QuotaBusyError("quota occupé")
        self.reading = True
        try:
            yield
        finally:
            self.reading = False

    def photographer(self, *, lease: Callable[[], int]) -> XmSnapshots:
        facts = {
            role: DisposableFacts(database="traderia_test_photo", role=role, kind=EnvironmentKind.SIMULATION)
            for role in ("tia_control", "tia_exec")
        }
        return XmSnapshots(
            open_development(
                orders=self.broker,
                reads=AccountReads(self.broker, account=ACCOUNT, session_epoch=lambda: 1),
                control=facts["tia_control"],
                execution=facts["tia_exec"],
                account=ACCOUNT,
            ),
            store=self.store,
            lease=lease,
            brief=self.brief,
            seen=lambda: self.passed,
            not_empty=lambda: self.not_empty.append(len(self.store.written)),
            newest_price_msc=lambda: self.newest,
            markets_closed=lambda: self.closed,
            normalizer=self.hours,
            clock=self.clock,
            monotonic=lambda: self.seconds,
        )

    def quote(self, bid: str) -> BrokerTick:
        return self.broker.push_tick(FX, Decimal(bid), Decimal(bid) + Decimal("0.00010"))

    def opens(self, *, stop: Decimal | None = STOP) -> int:
        return self.broker.inject_position(FX, Side.BUY, Decimal("0.02"), stop_loss=stop)

    def passes(self, seconds: float = 1) -> bool:
        """Un passage : le temps avance, les positions se lisent, puis vient l'étape de la photographie."""
        self.seconds += seconds
        self.clock.advance(seconds)
        self.passed = self.broker.positions()
        return self.snapshots.write()

    @property
    def last(self) -> AccountSnapshot:
        return self.store.written[-1]


@pytest.fixture
def desk() -> Desk:
    return Desk()


def changed(monkeypatch: pytest.MonkeyPatch, **over: Any) -> None:
    """Le courtier rend ses positions avec un champ changé. À appeler avant de construire ``Desk``."""
    true = FakeBroker.positions

    def positions(self: FakeBroker, **filters: Any) -> tuple[BrokerPosition, ...]:
        return tuple(replace(one, **over) for one in true(self, **filters))

    monkeypatch.setattr(FakeBroker, "positions", positions)


# --- ce qui s'écrit ---------------------------------------------------------------------------------------------------


def test_the_account_and_every_position_are_written_as_read(desk: Desk) -> None:
    tickets = {desk.opens(), desk.opens(stop=None)}
    assert desk.passes() is True
    read = desk.broker.account_info()
    assert len(desk.store.written) == 1
    assert (desk.last.account_ref, desk.last.mode, desk.last.data_origin) == (
        SESSION,
        TradingMode.DEMO,
        DataOrigin.SIMULATED,
    )
    assert (desk.last.balance, desk.last.equity, desk.last.margin) == (read.balance, read.equity, read.margin)
    assert {one.position_ticket for one in desk.last.positions} == tickets
    assert {one.stop_loss for one in desk.last.positions} == {STOP, None}  # une position sans stop se voit
    assert desk.last.captured_at == desk.clock.now()
    assert desk.last.server_time == START  # l'heure du dernier prix, jamais celle du poste


def test_an_empty_account_is_written_as_empty(desk: Desk) -> None:
    assert desk.passes() is True
    assert desk.last.positions == ()


def test_no_price_is_ever_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(self: FakeBroker, symbol: str) -> BrokerTick:
        raise AssertionError(symbol)

    monkeypatch.setattr(FakeBroker, "last_tick", refuse)
    desk = Desk()
    desk.opens()
    assert desk.passes() is True


def test_five_reads_in_one_brief_block(monkeypatch: pytest.MonkeyPatch) -> None:
    """À vide, le quota rend une lecture toutes les 0,3 seconde, et le bloc n'attend que deux secondes en tout."""
    calls: list[tuple[str, bool]] = []

    def counted(name: str) -> None:
        true = getattr(FakeBroker, name)

        def read(self: FakeBroker, **filters: Any) -> Any:
            calls.append((name, bench.reading))
            return true(self, **filters)

        monkeypatch.setattr(FakeBroker, name, read)

    for name in ("terminal_info", "account_info", "positions"):
        counted(name)
    bench = Desk()
    calls.clear()
    assert bench.snapshots.write() is True
    assert calls == [
        (name, True) for name in ("terminal_info", "positions", "account_info", "terminal_info", "account_info")
    ]


# --- la cadence -------------------------------------------------------------------------------------------------------


def test_nothing_new_waits_for_the_period(desk: Desk) -> None:
    desk.opens()
    assert desk.passes() is True
    desk.quote("1.10500")  # le résultat change, les positions non
    for _ in range(PERIOD_SECONDS - 1):
        assert desk.passes() is True
    assert len(desk.store.written) == 1
    assert desk.passes() is True
    assert len(desk.store.written) == 2


def test_a_change_is_written_at_the_next_pass(desk: Desk) -> None:
    desk.passes()
    desk.opens()
    desk.passes()
    assert [len(one.positions) for one in desk.store.written] == [0, 1]
    desk.passes()
    assert len(desk.store.written) == 2


@pytest.mark.parametrize(
    "over", [{"volume": Decimal("0.01")}, {"stop_loss": Decimal("1.06000")}, {"take_profit": Decimal("1.20000")}]
)
def test_a_part_closed_or_a_level_moved_is_a_change(desk: Desk, over: dict[str, Any]) -> None:
    desk.opens()
    desk.passes()
    desk.seconds += 1
    desk.passed = tuple(replace(one, **over) for one in desk.broker.positions())
    assert desk.snapshots.write() is True
    assert len(desk.store.written) == 2


def test_the_positions_written_are_read_again(desk: Desk) -> None:
    """Une position ouverte après la lecture du passage est déjà dans la photographie."""
    desk.passed = ()
    desk.opens()
    assert desk.snapshots.write() is True
    assert len(desk.last.positions) == 1


def test_a_pass_without_positions_read_only_follows_the_period(desk: Desk) -> None:
    desk.passes()
    desk.opens()
    desk.passed = None
    assert desk.snapshots.write() is True
    assert len(desk.store.written) == 1
    desk.seconds += PERIOD_SECONDS
    assert desk.snapshots.write() is True
    assert len(desk.store.written) == 2


# --- entière, ou rien -------------------------------------------------------------------------------------------------


def test_one_refused_hour_refuses_the_whole_photograph(desk: Desk) -> None:
    desk.passes()
    desk.opens()
    desk.clock.advance(1)
    desk.opens()
    desk.hours.refused = desk.broker.positions()[1].open_time_msc
    with capture_logs() as logs:
        for _ in range(RETRY_SECONDS * 3):  # moins de deux minutes : le refus se dit, pas encore le retard
            assert desk.passes() is False
    assert len(desk.store.written) == 1  # l'écran garde celle d'avant, avec son heure
    assert "texte-du-compte" not in str(logs)
    assert [(log["event"], log["log_level"], log["reason"], log["error_type"]) for log in logs] == [
        (REFUSED, "warning", "UNUSABLE", "ClockError")
    ]
    desk.hours.refused = None
    with capture_logs() as logs:
        assert desk.passes(RETRY_SECONDS) is True
    assert len(desk.last.positions) == 2
    assert [log["event"] for log in logs] == ["xm_snapshots.written_again"]


@pytest.mark.parametrize("hour", [0, -1])
def test_a_position_without_an_hour_is_never_dated_from_1970(monkeypatch: pytest.MonkeyPatch, hour: int) -> None:
    changed(monkeypatch, open_time_msc=hour)
    desk = Desk()
    desk.opens()
    with capture_logs() as logs:
        assert desk.passes() is False
    assert desk.store.written == []
    assert [log["reason"] for log in logs] == ["POSITION_HOUR_MISSING"]


@pytest.mark.parametrize("hour", OUT_OF_CALENDAR)
def test_a_price_hour_out_of_any_calendar_is_refused_then_forgotten(desk: Desk, hour: int) -> None:
    """Une erreur qui sortirait d'ici passerait pour un défaut du programme : entrées fermées jusqu'au redémarrage."""
    right, desk.newest = desk.newest, hour
    with capture_logs() as logs:
        assert desk.passes() is False
    assert desk.store.written == []
    assert [(log["reason"], log["error_type"]) for log in logs] == [("UNUSABLE", "OverflowError")]
    desk.newest = right
    assert desk.passes(RETRY_SECONDS) is True
    assert desk.snapshots.doubts() == ()


@pytest.mark.parametrize("hour", OUT_OF_CALENDAR)
def test_an_opening_hour_out_of_any_calendar_is_refused_then_forgotten(
    monkeypatch: pytest.MonkeyPatch, hour: int
) -> None:
    true = FakeBroker.positions
    wrong = [hour]

    def positions(self: FakeBroker, **filters: Any) -> tuple[BrokerPosition, ...]:
        found = true(self, **filters)
        return tuple(replace(one, open_time_msc=wrong[0]) for one in found) if wrong else found

    monkeypatch.setattr(FakeBroker, "positions", positions)
    desk = Desk()
    desk.opens()
    with capture_logs() as logs:
        assert desk.passes() is False
    assert desk.store.written == []
    assert [(log["reason"], log["error_type"]) for log in logs] == [("UNUSABLE", "OverflowError")]
    wrong.clear()
    assert desk.passes(RETRY_SECONDS) is True
    assert len(desk.last.positions) == 1


def test_without_any_price_read_the_hour_is_unknown(desk: Desk) -> None:
    desk.newest = None
    with capture_logs() as logs:
        assert desk.passes() is False
    assert desk.store.written == []
    assert [log["reason"] for log in logs] == ["NO_SERVER_HOUR"]


# --- ce qui remonte à la boucle ---------------------------------------------------------------------------------------


def test_an_empty_list_with_a_used_margin_is_never_written(monkeypatch: pytest.MonkeyPatch) -> None:
    """L'écran dirait « aucune position » alors qu'une position existe."""

    def nothing(self: FakeBroker, **filters: Any) -> tuple[BrokerPosition, ...]:
        return ()

    monkeypatch.setattr(FakeBroker, "positions", nothing)
    desk = Desk()
    desk.opens()
    assert desk.broker.account_info().margin > 0
    with pytest.raises(UnprovenReadingError, match="marge"):
        desk.snapshots.write()
    assert desk.store.written == []


def test_another_account_is_never_photographed(monkeypatch: pytest.MonkeyPatch) -> None:
    true = FakeBroker.account_info

    def other(self: FakeBroker) -> BrokerAccountInfo:
        return replace(true(self), login=ACCOUNT.login + 1)

    monkeypatch.setattr(FakeBroker, "account_info", other)
    desk = Desk()
    with pytest.raises(AccountChangedError):
        desk.snapshots.write()
    assert desk.store.written == []


def test_a_lease_taken_during_the_reading_writes_nothing(desk: Desk) -> None:
    leases = iter((7, 8))
    desk.snapshots = desk.photographer(lease=lambda: next(leases))
    with pytest.raises(UnprovenReadingError, match="bail"):
        desk.snapshots.write()
    assert desk.store.written == []


def test_a_lost_terminal_is_told_to_the_loop(desk: Desk) -> None:
    desk.broker.disconnect()
    with pytest.raises(BrokerDisconnectedError):
        desk.snapshots.write()
    assert desk.store.written == []


# --- « compte vide », démenti par cette lecture -----------------------------------------------------------------------


def test_an_empty_list_with_a_used_margin_is_told_before_the_error_goes_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FakeBroker, "positions", lambda self, **filters: ())
    desk = Desk()
    desk.opens()
    with pytest.raises(UnprovenReadingError, match="marge"):
        desk.snapshots.write()
    assert desk.not_empty == [0]


def test_a_ticket_given_twice_is_told_too(monkeypatch: pytest.MonkeyPatch) -> None:
    true = FakeBroker.positions
    monkeypatch.setattr(FakeBroker, "positions", lambda self, **filters: true(self, **filters) * 2)
    desk = Desk()
    desk.opens()
    with pytest.raises(UnprovenReadingError, match="deux fois"):
        desk.snapshots.write()
    assert desk.not_empty == [0]


def test_a_position_seen_here_is_told_before_anything_is_written(desk: Desk) -> None:
    """La lecture du passage l'avait manquée : elle date d'avant."""
    desk.passed = ()
    desk.opens()
    assert desk.snapshots.write() is True
    assert desk.not_empty == [0]


def test_a_position_seen_here_is_told_even_if_the_reading_breaks_after_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """La marge ne se lit plus : rien n'est prouvé, mais la position a été vue."""
    true = FakeBroker.account_info
    broken: list[str] = []

    def account_info(self: FakeBroker) -> BrokerAccountInfo:
        if broken:
            raise BrokerError(broken[0])
        return true(self)

    monkeypatch.setattr(FakeBroker, "account_info", account_info)  # avant ``Desk`` : ses lectures la retiennent
    desk = Desk()
    desk.opens()
    broken.append("marge illisible")
    with pytest.raises(BrokerError, match="marge illisible"):
        desk.snapshots.write()
    assert desk.store.written == []
    assert desk.not_empty == [0]


@pytest.mark.parametrize("refusal", ["no-price", "base"])
def test_a_position_seen_here_is_told_even_if_nothing_is_written(desk: Desk, refusal: str) -> None:
    desk.opens()
    if refusal == "no-price":
        desk.newest = None
    else:
        desk.store.error = OperationalError("requête", {}, Exception("adresse-de-la-base"))
    with suppress(OperationalError):
        assert desk.snapshots.write() is False
    assert desk.store.written == []
    assert desk.not_empty == [0]


def quiet(desk: Desk) -> None:
    assert desk.passes() is True


def no_price(desk: Desk) -> None:
    desk.newest = None
    assert desk.passes() is False


def base_down(desk: Desk) -> None:
    desk.store.error = OperationalError("requête", {}, Exception("adresse-de-la-base"))
    with pytest.raises(OperationalError):
        desk.passes()


def quota_busy(desk: Desk) -> None:
    desk.busy = True
    with pytest.raises(QuotaBusyError):
        desk.passes()


def terminal_gone(desk: Desk) -> None:
    desk.broker.disconnect()
    with pytest.raises(BrokerDisconnectedError):
        desk.snapshots.write()


def link_down(desk: Desk) -> None:
    desk.broker.lose_server_link()
    with pytest.raises(UnprovenReadingError, match="liaison"):
        desk.snapshots.write()


def not_due(desk: Desk) -> None:
    desk.passes()
    assert desk.passes() is True
    assert len(desk.store.written) == 1


@pytest.mark.parametrize("trouble", [quiet, no_price, base_down, quota_busy, terminal_gone, link_down, not_due])
def test_an_empty_account_stays_believed_empty_when_the_reading_says_nothing_else(
    desk: Desk, trouble: Callable[[Desk], None]
) -> None:
    """Oublier à tort ferait compter une coupure de la base comme si des positions étaient ouvertes."""
    trouble(desk)
    assert desk.not_empty == []


# --- la base manque ---------------------------------------------------------------------------------------------------


def test_after_a_failure_of_the_base_the_photograph_stays_due(desk: Desk) -> None:
    desk.store.error = OperationalError("requête", {}, Exception("adresse-de-la-base"))
    with pytest.raises(OperationalError):
        desk.passes()
    desk.store.error = None
    for _ in range(RETRY_SECONDS - 1):
        assert desk.passes() is False
    assert desk.store.written == []
    assert desk.passes() is True
    assert len(desk.store.written) == 1


# --- en retard : les entrées ------------------------------------------------------------------------------------------


def test_the_entries_are_closed_until_the_first_photograph(desk: Desk) -> None:
    assert desk.snapshots.doubts() == (LATE,)
    desk.passes()
    assert desk.snapshots.doubts() == ()


def test_a_photograph_not_written_closes_the_entries_of_the_next_pass(desk: Desk) -> None:
    """La boucle prend les intentions avant d'écrire : le doute doit durer d'un passage à l'autre."""
    desk.passes()
    desk.newest = None
    desk.opens()
    assert desk.snapshots.doubts() == ()  # rien n'est encore dû
    assert desk.passes() is False
    for _ in range(RETRY_SECONDS - 1):
        assert desk.snapshots.doubts() == (LATE,)
        assert desk.passes() is False
    desk.newest = desk.quote("1.10000").time_msc
    assert desk.passes() is True
    assert desk.snapshots.doubts() == ()


def test_an_error_that_goes_up_closes_the_entries_too(desk: Desk) -> None:
    desk.passes()
    desk.store.error = OperationalError("requête", {}, Exception("adresse-de-la-base"))
    with pytest.raises(OperationalError):
        desk.passes(PERIOD_SECONDS)
    assert desk.snapshots.doubts() == (LATE,)


def test_a_change_just_after_a_photograph_does_not_wait_for_the_retry(desk: Desk) -> None:
    desk.newest = None
    assert desk.passes() is False
    desk.newest = desk.quote("1.10000").time_msc
    assert desk.passes(RETRY_SECONDS) is True
    desk.opens()
    assert desk.passes() is True
    assert len(desk.last.positions) == 1


# --- ce qui se dit au propriétaire ------------------------------------------------------------------------------------


def said(desk: Desk, seconds: int) -> list[tuple[str, str | None]]:
    """Les lignes critiques et leur raison, un passage par seconde."""
    with capture_logs() as logs:
        for _ in range(seconds):
            desk.passes()
    return [(log["event"], log.get("reason")) for log in logs if log["log_level"] == "critical"]


def test_a_refusal_at_the_start_is_critical_only_when_it_lasts(desk: Desk) -> None:
    desk.newest = None
    assert said(desk, LATE_SECONDS - 1) == []
    late = ("xm_snapshots.late", "NO_SERVER_HOUR")
    assert said(desk, AGAIN) == [late]
    assert said(desk, 1) == [late]  # cinq minutes après la première : elle se répète
    desk.newest = desk.quote("1.10000").time_msc
    with capture_logs() as logs:
        for _ in range(2 * RETRY_SECONDS):
            desk.passes()
    assert [log["event"] for log in logs] == ["xm_snapshots.written_again"]


def test_a_start_on_a_closed_market_waits_without_an_alert(desk: Desk) -> None:
    """Un week-end normal n'écrit rien de critique. À l'ouverture, un prix qui ne vient toujours pas se dit."""
    desk.newest, desk.closed = None, True
    assert said(desk, 4 * LATE_SECONDS) == []
    assert desk.snapshots.doubts() == (LATE,)
    desk.closed = False
    assert said(desk, 1) == [("xm_snapshots.late", "NO_SERVER_HOUR")]


def test_a_closed_market_hides_no_other_cause(desk: Desk) -> None:
    desk.closed = True
    desk.opens()
    desk.hours.refused = desk.broker.positions()[0].open_time_msc
    assert said(desk, LATE_SECONDS + 1) == [("xm_snapshots.late", "UNUSABLE")]


def test_two_minutes_late_is_told_whatever_the_cause(desk: Desk) -> None:
    """Ici, la base refuse chaque essai : aucun refus de la photographie ne l'aurait dit."""
    desk.passes()
    desk.store.error = OperationalError("requête", {}, Exception("adresse-de-la-base"))
    told: list[tuple[str, str]] = []
    for second in range(PERIOD_SECONDS + LATE_SECONDS + RETRY_SECONDS * 2):
        with capture_logs() as logs, suppress(OperationalError):
            desk.passes()
        told += [(log["event"], log["log_level"]) for log in logs]
        assert bool(told) is (second + 1 >= PERIOD_SECONDS + LATE_SECONDS)
    assert told == [("xm_snapshots.late", "critical")]
    desk.store.error = None
    with capture_logs() as logs:
        assert desk.passes(RETRY_SECONDS) is True
    assert [log["event"] for log in logs] == ["xm_snapshots.written_again"]
