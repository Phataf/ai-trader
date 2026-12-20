"""Une sortie décidée pendant la reconstruction part toujours et s'écrit (1.7.3, partie sorties, lot S2).

Règle du propriétaire, appliquée par la coordination : aucune sortie n'est retenue par l'état du carnet, ni par son
absence. Avant la relecture, le devoir s'écrit en ajout seul, sans lire ; la relecture se fait par rattrapage (tout,
puis les queues écrites entre-temps), sans verrou pendant les entrées-sorties ; la bascule, sous un verrou court,
fusionne les ajouts que le rattrapage n'a pas lus. Une écriture qui échoue ne retient pas la sortie : journal critique.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import timedelta
from uuid import uuid4

import pytest
from structlog.testing import capture_logs

from tests.factories import NOW
from traderia.control.exit_book import ExitDone, ExitEvent, ExitOpened, ExitStoreError, MemoryExitDutyStore
from traderia.control_service.exit_recovery import ExitRecovery, RecoveryPhase
from traderia.core.contracts.enums import ManagementReason
from traderia.core.ports import FixedClock

pytestmark = pytest.mark.unit

A, B = "xm-demo-a", "xm-demo-b"
R = ManagementReason


def recovery(store: MemoryExitDutyStore) -> ExitRecovery:
    return ExitRecovery(store, FixedClock(NOW + timedelta(seconds=2)), accounts=frozenset({A, B}))


def open_tickets(rec: ExitRecovery, account: str = A) -> list[int]:
    assert rec.book is not None
    return [d.position_ticket for d in rec.book.open_duties(account)]


# --- avant la relecture ---------------------------------------------------------------------------------------------


def test_an_exit_decided_before_the_journal_is_read_is_written_without_reading() -> None:
    store = MemoryExitDutyStore()
    rec = recovery(store)
    rec.exit_decided(A, 7, R.KILL_SWITCH)
    assert rec.phase(A) is RecoveryPhase.REBUILDING and rec.book is None
    assert store.events() == (
        ExitOpened(account_ref=A, position_ticket=7, reason=R.KILL_SWITCH, at=NOW + timedelta(seconds=2)),
    )
    assert rec.rebuild() is True
    assert open_tickets(rec) == [7]


def test_an_exit_written_early_joins_the_exit_already_open_on_the_position() -> None:
    store = MemoryExitDutyStore()
    store.append(ExitOpened(account_ref=A, position_ticket=7, reason=R.MISSING_STOP, at=NOW))
    rec = recovery(store)
    rec.exit_decided(A, 7, R.HOLDING_RULE)
    rec.rebuild()
    assert open_tickets(rec) == [7]
    assert rec.book is not None and set(rec.book.reasons(A, 7)) == {R.MISSING_STOP, R.HOLDING_RULE}


def test_after_the_switch_an_exit_goes_through_the_book() -> None:
    store = MemoryExitDutyStore()
    rec = recovery(store)
    rec.rebuild()
    rec.exit_decided(A, 7, R.RISK_ENGINE)
    rec.exit_decided(A, 7, R.RISK_ENGINE)  # même raison : rien de plus
    assert open_tickets(rec) == [7] and len(store.events()) == 1


def test_an_exit_decided_while_the_journal_is_unreadable_is_still_written() -> None:
    store = MemoryExitDutyStore()
    store.append(ExitOpened(account_ref=A, position_ticket=7, reason=R.INTENT, at=NOW))  # refusé à la relecture
    rec = recovery(store)
    assert rec.rebuild() is False
    rec.exit_decided(A, 8, R.MISSING_STOP)
    assert store.events()[-1].position_ticket == 8


# --- l'écriture échoue : la sortie n'est pas retenue ----------------------------------------------------------------


class Unwritable(MemoryExitDutyStore):
    def append(self, event: ExitEvent) -> int:
        raise ExitStoreError("journal indisponible")


@pytest.mark.parametrize("rebuilt", [False, True], ids=["avant-relecture", "apres-bascule"])
def test_an_exit_that_cannot_be_written_returns_and_logs_a_critical_event(rebuilt: bool) -> None:
    rec = recovery(Unwritable())
    if rebuilt:
        assert rec.rebuild() is True
    with capture_logs() as logs:
        rec.exit_decided(A, 7, R.KILL_SWITCH)  # ne lève pas : l'émission continue
    events = [e for e in logs if e["event"] == "exit_duty_not_written"]
    assert [(e["log_level"], e["account_ref"], e["position_ticket"]) for e in events] == [("critical", A, 7)]
    assert "journal indisponible" not in repr(logs)


def test_an_exit_decided_by_an_intent_returns_and_logs_a_critical_event() -> None:
    """Pas de suivi d'une sortie d'intention avant l'ADR 0039 ; l'appel ne retient rien pour autant."""
    store = MemoryExitDutyStore()
    rec = recovery(store)
    rec.rebuild()
    with capture_logs() as logs:
        rec.exit_decided(A, 7, R.INTENT)
    assert [e["log_level"] for e in logs if e["event"] == "exit_duty_not_tracked"] == ["critical"]
    assert store.events() == ()


def test_a_journal_that_cannot_be_read_keeps_rebuilding_and_logs_a_critical_event() -> None:
    class Unreadable(MemoryExitDutyStore):
        def read_after(self, after: int) -> tuple[tuple[int, ExitEvent], ...]:
            raise ExitStoreError("base indisponible")

    rec = recovery(Unreadable())
    with capture_logs() as logs:
        assert rec.rebuild() is False
    assert rec.phase(A) is RecoveryPhase.REBUILDING
    assert [e["log_level"] for e in logs if e["event"] == "exit_journal_unreadable"] == ["critical"]


# --- rattrapage et bascule ------------------------------------------------------------------------------------------


class Blocking(MemoryExitDutyStore):
    """La première lecture fige ce qu'elle rend, puis attend ``release`` ; les suivantes lisent normalement."""

    def __init__(self) -> None:
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()
        self._first = True

    def read_after(self, after: int) -> tuple[tuple[int, ExitEvent], ...]:
        read = super().read_after(after)
        if self._first:
            self._first = False
            self.entered.set()
            assert self.release.wait(timeout=10)
        return read


def test_an_exit_decided_during_a_blocked_reading_returns_and_is_in_the_book_after_the_switch() -> None:
    store = Blocking()
    store.append(ExitOpened(account_ref=A, position_ticket=5, reason=R.MISSING_STOP, at=NOW))
    rec = recovery(store)
    rebuilt: list[bool] = []
    reader = threading.Thread(target=lambda: rebuilt.append(rec.rebuild()))
    reader.start()
    assert store.entered.wait(timeout=5)
    writer = threading.Thread(target=rec.exit_decided, args=(A, 7, R.KILL_SWITCH))
    writer.start()
    writer.join(timeout=5)
    assert not writer.is_alive()  # revenu sans attendre la relecture
    assert reader.is_alive()  # la relecture est toujours bloquée
    store.release.set()
    reader.join(timeout=5)
    assert rebuilt == [True]
    assert open_tickets(rec) == [5, 7]


class Hooked(MemoryExitDutyStore):
    """Appelle ``hook`` au moment où une lecture rend une queue vide : juste avant la bascule."""

    def __init__(self) -> None:
        super().__init__()
        self.hook: Callable[[], None] | None = None

    def read_after(self, after: int) -> tuple[tuple[int, ExitEvent], ...]:
        read = super().read_after(after)
        if not read and self.hook is not None:
            hook, self.hook = self.hook, None
            hook()
        return read


def test_an_exit_written_between_the_last_tail_and_the_switch_is_not_lost() -> None:
    store = Hooked()
    store.append(ExitOpened(account_ref=A, position_ticket=5, reason=R.MISSING_STOP, at=NOW))
    rec = recovery(store)
    store.hook = lambda: rec.exit_decided(A, 7, R.KILL_SWITCH)
    assert rec.rebuild() is True
    assert open_tickets(rec) == [5, 7]
    assert len(store.events()) == 2


def test_an_early_exit_already_read_by_the_catch_up_is_not_applied_twice() -> None:
    """Dédoublonnage par numéro : la bascule ignore un ajout de numéro au plus le dernier lu. Réappliqué, l'ajout
    rouvrirait ici une sortie que le journal a terminée ensuite."""
    store = MemoryExitDutyStore()
    rec = recovery(store)
    rec.exit_decided(A, 7, R.KILL_SWITCH)  # gardé pour la bascule, et lu aussi par le rattrapage
    store.append(
        ExitDone(
            account_ref=A,
            position_ticket=7,
            positions_read_at=NOW + timedelta(seconds=3),
            first_reading_id=uuid4(),
            second_reading_id=uuid4(),
            at=NOW,
        )
    )
    assert rec.rebuild() is True
    assert open_tickets(rec) == []
    assert rec.book is not None and [h.done_at for h in rec.book.held()] == [NOW + timedelta(seconds=3)]
