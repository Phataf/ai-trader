"""Lectures des positions transmises au carnet des sorties (ADR 0044) : ``traderia.runtime.exits``.

``ExitRecovery`` (jalon 1.7.3, S4/S5) sert déjà ``exits_due``, en échec fermé : ``None`` tant que le journal n'est pas
relu ou que le compte n'a eu aucune lecture complète de ses positions. Il lui faut, de l'extérieur, chaque lecture
complète des positions du compte : c'est ``ExitPositionsFeed``. Règles :

- la lecture passe par ``control.absence.read_snapshot`` (seul constructeur d'une photographie hors des tests), avec
  l'horloge injectée et une horloge monotone injectée, puis par ``ExitRecovery.positions_read`` ;
- une lecture qui échoue (même ensemble que ``runtime/broker.py`` : ``BrokerError`` et ``ValueError``, dont un ticket
  en double) ne transmet rien et laisse un avertissement ; toute autre erreur remonte ;
- une écriture du journal qui échoue (``ExitStoreError``) laisse un journal critique, et la sortie reste due ; la
  lecture suivante la termine ;
- les journaux ne portent que le compte et le type d'erreur, jamais le contenu d'une lecture ;
- une sortie ne se termine que sur deux lectures sans sa position, à 10 s au moins sur **les deux** horloges : la règle
  reste dans ``control.absence`` ; la racine n'en porte aucune.

Le lecteur est supposé lié au compte qu'il annonce : l'identité (identifiant et serveur) est vérifiée par la liaison du
connecteur, pas ici. La composition du point d'entrée devra prouver un lecteur par compte.
"""

from __future__ import annotations

from collections.abc import MutableMapping
from datetime import timedelta
from typing import Any

import pytest
from structlog.testing import capture_logs

from tests.factories import NOW
from tests.unit.test_control_positions_snapshot_read import Mono, Reader, position
from traderia.control.absence import PositionsSnapshot
from traderia.control.exit_book import ExitDone, ExitEvent, ExitOpened, ExitStoreError, MemoryExitDutyStore
from traderia.control_service.exit_recovery import ExitRecovery, RecoveryPhase
from traderia.core.contracts.enums import ManagementReason
from traderia.core.ports import BrokerDisconnectedError, BrokerError, FixedClock
from traderia.runtime import broker as runtime_broker
from traderia.runtime import exits as runtime_exits
from traderia.runtime.exits import ExitPositionsFeed

pytestmark = pytest.mark.unit

A = "xm-demo-a"
HELD = 7


class FlakyStore(MemoryExitDutyStore):
    """Journal en mémoire dont l'écriture d'une fin de sortie peut échouer."""

    def __init__(self) -> None:
        super().__init__()
        self.refuse_done = False

    def append(self, event: ExitEvent) -> int:
        if self.refuse_done and isinstance(event, ExitDone):
            raise ExitStoreError("journal indisponible")
        return super().append(event)


class Recording(ExitRecovery):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.seen: list[tuple[str, PositionsSnapshot]] = []

    def positions_read(self, account_ref: str, snapshot: PositionsSnapshot) -> bool:
        self.seen.append((account_ref, snapshot))
        return super().positions_read(account_ref, snapshot)


class Bench:
    def __init__(self, *, rebuilt: bool = True, accounts: frozenset[str] = frozenset({A})) -> None:
        self.clock = FixedClock(NOW)
        self.mono = Mono(1000.0)
        self.store = FlakyStore()
        self.store.append(
            ExitOpened(
                account_ref=A,
                position_ticket=HELD,
                reason=ManagementReason.MISSING_STOP,
                at=NOW - timedelta(minutes=1),
            )
        )
        self.recovery = Recording(self.store, self.clock, accounts=accounts)
        if rebuilt:
            assert self.recovery.rebuild()
        self.reader = Reader(position(HELD))
        self.feed = ExitPositionsFeed(
            recovery=self.recovery, reader=self.reader, account_ref=A, clock=self.clock, monotonic=self.mono
        )

    def later(self, wall: float, mono: float | None = None) -> None:
        self.clock.advance(wall)
        self.mono.value += wall if mono is None else mono

    def due(self) -> tuple[int, ...] | None:
        found = self.recovery.exits_due(A, as_of=self.clock.now())
        return None if found is None else found.position_tickets

    def gone(self) -> None:
        """Le courtier a fermé la position."""
        self.reader.answer = ()


def events(logs: list[MutableMapping[str, Any]], name: str) -> list[MutableMapping[str, Any]]:
    return [entry for entry in logs if entry["event"] == name]


# --- avant et après la relecture du journal ---------------------------------------------------------------------------


def test_before_the_journal_is_reread_nothing_is_fed_and_nothing_is_answered() -> None:
    bench = Bench(rebuilt=False)
    assert bench.feed.read() is False
    assert bench.recovery.phase(A) is RecoveryPhase.REBUILDING
    assert bench.due() is None


def test_the_first_good_read_opens_the_account() -> None:
    bench = Bench()
    assert bench.due() is None  # aucune lecture complète : aucune réponse
    assert bench.feed.read() is True
    assert bench.recovery.phase(A) is RecoveryPhase.OPEN
    assert bench.due() == (HELD,)


def test_an_account_the_recovery_does_not_expect_is_fed_nothing() -> None:
    bench = Bench(accounts=frozenset({"xm-demo-b"}))
    assert bench.feed.read() is False
    assert bench.recovery.phase(A) is RecoveryPhase.EXITS_ONLY


def test_the_snapshot_carries_the_feed_account_and_both_clocks() -> None:
    bench = Bench()
    bench.feed.read()
    [(account_ref, snapshot)] = bench.recovery.seen
    assert account_ref == A and snapshot.account_ref == A
    assert snapshot.at == NOW and snapshot.monotonic == 1000.0
    assert snapshot.tickets == frozenset({HELD})
    assert bench.reader.calls == [{"symbol": None, "magic": None, "comment": None}]  # aucun filtre


# --- fin d'une sortie : deux lectures sans la position, à 10 s au moins sur les deux horloges -----------------------


def test_two_reads_ten_seconds_apart_without_the_position_end_the_exit() -> None:
    bench = Bench()
    bench.feed.read()
    bench.gone()
    bench.later(1)
    assert bench.feed.read() is True
    assert bench.due() == (HELD,)  # une seule lecture sans la position : rien ne se termine
    bench.later(10)
    assert bench.feed.read() is True
    assert bench.due() == (HELD,)  # finie à l'instant même de la lecture : elle compte encore (173-Q3)
    bench.later(1)
    assert bench.due() == ()
    assert sum(isinstance(e, ExitDone) for e in bench.store.events()) == 1


@pytest.mark.parametrize(
    ("wall", "mono"),
    [(9, 9), (10, 9), (9, 10)],
    ids=["both-short", "monotonic-short", "wall-short"],
)
def test_two_reads_closer_than_ten_seconds_on_either_clock_keep_the_exit_due(wall: float, mono: float) -> None:
    bench = Bench()
    bench.feed.read()
    bench.gone()
    bench.later(1)
    bench.feed.read()
    bench.later(wall, mono)
    assert bench.feed.read() is True
    assert bench.due() == (HELD,)
    assert not any(isinstance(e, ExitDone) for e in bench.store.events())


# --- lectures qui échouent -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [BrokerDisconnectedError("terminal non connecté"), BrokerError("lecture"), ValueError("réponse illisible")],
    ids=["disconnected", "broker", "value"],
)
def test_a_failed_read_before_the_first_good_one_feeds_nothing(error: Exception) -> None:
    bench = Bench()
    bench.reader.error = error
    with capture_logs() as logs:
        assert bench.feed.read() is False
    assert bench.recovery.seen == []
    assert bench.recovery.phase(A) is RecoveryPhase.EXITS_ONLY
    assert bench.due() is None
    [entry] = events(logs, "runtime.exit_positions_unread")
    assert entry["log_level"] == "warning"
    assert set(entry) == {"event", "log_level", "account_ref", "error_type"}
    assert entry["account_ref"] == A and entry["error_type"] == type(error).__name__


def test_a_failed_read_after_opening_leaves_the_due_exits_as_they_were() -> None:
    bench = Bench()
    bench.feed.read()
    bench.gone()
    bench.later(1)
    bench.feed.read()
    bench.reader.error = BrokerDisconnectedError("terminal non connecté")
    bench.later(10)
    assert bench.feed.read() is False
    assert bench.due() == (HELD,)
    bench.reader.error = None
    bench.later(1)
    assert bench.feed.read() is True  # la lecture manquée ne compte pas : celle-ci, à 11 s de la première, suffit
    bench.later(1)
    assert bench.due() == ()


def test_a_ticket_given_twice_is_an_incomplete_read_and_feeds_nothing() -> None:
    bench = Bench()
    bench.reader.answer = (position(HELD), position(HELD))
    with capture_logs() as logs:
        assert bench.feed.read() is False
    assert bench.recovery.seen == []
    assert bench.recovery.phase(A) is RecoveryPhase.EXITS_ONLY
    [entry] = events(logs, "runtime.exit_positions_unread")
    assert entry["error_type"] == "PartialPositionsReadError"


def test_an_error_that_is_not_a_read_failure_is_never_swallowed() -> None:
    bench = Bench()
    bench.reader.error = RuntimeError("défaut de programmation")
    with pytest.raises(RuntimeError, match="défaut de programmation"):
        bench.feed.read()


def test_the_feed_catches_exactly_the_errors_the_broker_reader_catches() -> None:
    assert runtime_exits._READ_ERRORS == runtime_broker._READ_ERRORS


# --- écriture du journal qui échoue ----------------------------------------------------------------------------------


def test_a_failed_journal_write_keeps_the_exit_due_and_the_next_read_ends_it() -> None:
    bench = Bench()
    bench.feed.read()
    bench.gone()
    bench.later(1)
    bench.feed.read()
    bench.later(10)
    bench.store.refuse_done = True
    with capture_logs() as logs:
        assert bench.feed.read() is False
    assert bench.due() == (HELD,)
    [entry] = events(logs, "runtime.exit_journal_write_failed")
    assert entry["log_level"] == "critical"
    assert set(entry) == {"event", "log_level", "account_ref", "error_type"}
    assert entry["account_ref"] == A and entry["error_type"] == "ExitStoreError"
    bench.store.refuse_done = False
    bench.later(1)
    assert bench.feed.read() is True
    assert bench.due() == ()
    assert sum(isinstance(e, ExitDone) for e in bench.store.events()) == 1  # écrite une fois, reprise telle quelle
