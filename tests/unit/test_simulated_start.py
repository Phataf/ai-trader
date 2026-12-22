"""Démarrage d'une session **simulée** : l'ordre des gestes, et ce qui reste quand l'un d'eux échoue.

Le verrou de la base se prend avant toute lecture et se garde jusqu'à la fin. Une session restée sans fin est constatée
sous ce verrou et sous le bail de son compte, ce qui coupe l'ancien processus ; le démarrage se refuse ensuite. Rien
n'est tiré ni écrit pour la nouvelle session avant que tous les contrôles soient passés.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from tests.factories import NOW
from tests.simulation_support import scope, session_account
from tests.unit.test_simulated_session import AFTER, BEFORE, CLOSED, FIRST, NEXT, approved, end, session
from traderia.control.keys import HmacKeyRing
from traderia.control.simulation import ephemeral_keyring
from traderia.control_service.simulated_session import EmergencyStop, EndKind, Session, SessionEnd
from traderia.control_service.simulated_start import (
    SessionBusyError,
    StartFacts,
    StartRefusedError,
    constate_sessions,
    start_session,
)
from traderia.core.ports import FixedClock

pytestmark = pytest.mark.unit


class Base:
    """Port de démarrage en mémoire : chaque geste est noté dans l'ordre."""

    def __init__(self, *past: Session, **over: Any) -> None:
        facts: dict[str, Any] = {
            "sessions": past,
            "recorded": {item.account_ref: CLOSED for item in past},
            "stops": (),
            "mandate": approved(BEFORE),
            "accounts_with_commands": frozenset(),
            "names_of_number": frozenset(),
            "stop_asked": False,
        }
        facts.update(over)
        self.found = StartFacts(**facts)
        self.done: list[str] = []
        self.ends: list[tuple[str, SessionEnd]] = []
        self.failing: dict[str, Exception] = {}

    def _do(self, what: str) -> None:
        self.done.append(what)
        if what in self.failing:
            raise self.failing[what]

    def take_lock(self) -> None:
        self._do("lock")

    def release_lock(self) -> None:
        self._do("unlock")

    def facts(self, account_ref: str | None) -> StartFacts:
        self._do(f"read {account_ref}")
        return self.found

    def take_lease(self, account_ref: str) -> None:
        self._do(f"lease {account_ref}")

    def release_lease(self, account_ref: str) -> None:
        self._do(f"unlease {account_ref}")

    def record_started(self, account_ref: str, *, key_id: str) -> None:
        assert key_id.startswith(f"{account_ref}-")
        self._do(f"started {account_ref}")

    def record_end(self, account_ref: str, finished: SessionEnd) -> None:
        self.ends.append((account_ref, finished))
        self._do(f"ended {account_ref}")


def ring_of(name: str = NEXT) -> Callable[[], HmacKeyRing]:
    return lambda: ephemeral_keyring(scope(account=session_account(name)))


def start(base: Base, keyring: Callable[[], HmacKeyRing] | None = None) -> HmacKeyRing:
    return start_session(base, NEXT, clock=FixedClock(NOW), keyring=keyring or ring_of())


def refused(base: Base) -> StartRefusedError:
    drawn: list[str] = []

    def never() -> HmacKeyRing:
        drawn.append("key")
        raise AssertionError("aucune clé ne se tire avant la fin des contrôles")

    with pytest.raises(StartRefusedError) as caught:
        start(base, never)
    assert not drawn
    assert f"started {NEXT}" not in base.done
    assert base.done[-1] == "unlock"  # un refus rend le verrou
    return caught.value


def test_the_steps_of_a_start_are_always_in_the_same_order() -> None:
    base = Base(session(end()))
    ring = start(base)
    assert base.done == ["lock", f"read {NEXT}", f"lease {NEXT}", f"started {NEXT}"]  # verrou et bail gardés
    assert ring.active_key_id.startswith(f"{NEXT}-")


def test_a_second_start_reads_and_writes_nothing() -> None:
    base = Base(session(None))
    base.failing["lock"] = SessionBusyError("une session est en cours")
    with pytest.raises(SessionBusyError):
        start(base)
    assert base.done == ["lock"]
    assert base.ends == []


def test_a_session_left_without_an_end_is_constated_under_its_lease_then_the_start_refuses() -> None:
    base = Base(session(None), recorded={FIRST: replace(CLOSED, open_positions=2)}, mandate=approved(NOW))
    refused(base)
    assert base.done == ["lock", f"read {NEXT}", f"lease {FIRST}", f"ended {FIRST}", f"unlease {FIRST}", "unlock"]
    [(name, written)] = base.ends
    assert (name, written.kind, written.at, written.open_positions) == (FIRST, EndKind.NOT_CONSTATED, NOW, 2)


def test_an_end_that_the_base_contradicts_is_constated_too() -> None:
    base = Base(session(end()), recorded={FIRST: replace(CLOSED, ledger_seq=41)}, mandate=approved(AFTER))
    refused(base)
    assert [(name, written.kind) for name, written in base.ends] == [(FIRST, EndKind.NOT_CONSTATED)]


def test_every_refusal_is_told_at_once() -> None:
    stop = EmergencyStop(at=BEFORE, account_refs=(), lifted=False)
    found = refused(Base(session(end(EndKind.ON_LIMIT)), stops=(stop,), accounts_with_commands=frozenset({NEXT})))
    assert len(found.refusals) == 3
    assert all(reason in str(found) for reason in found.refusals)


def test_a_number_already_known_under_another_name_refuses() -> None:
    assert start(Base(names_of_number=frozenset({NEXT})))
    refused(Base(names_of_number=frozenset({"sim-fake"})))
    refused(Base(names_of_number=frozenset({NEXT, "sim-fake"})))


@pytest.mark.parametrize("step", [f"read {NEXT}", f"lease {NEXT}", f"started {NEXT}"])
def test_a_failed_step_gives_everything_back_and_is_raised(step: str) -> None:
    base = Base()
    base.failing[step] = OSError("panne")
    with pytest.raises(OSError, match="panne"):
        start(base)
    assert base.done[-1] == "unlock"
    assert (f"unlease {NEXT}" in base.done) is (step == f"started {NEXT}")


def test_a_lock_that_cannot_be_given_back_does_not_hide_the_first_failure() -> None:
    base = Base()
    base.failing |= {f"read {NEXT}": OSError("panne"), "unlock": RuntimeError("rendu impossible")}
    with pytest.raises(OSError, match="panne"):
        start(base)


# --- constater sans démarrer ------------------------------------------------------------------------------------------


def constate(base: Base) -> tuple[str, ...]:
    return constate_sessions(base, clock=FixedClock(NOW))


def test_the_command_records_an_end_and_starts_nothing() -> None:
    base = Base(session(None))
    assert constate(base) == (FIRST,)
    assert [step.split()[0] for step in base.done] == ["lock", "read", "lease", "ended", "unlease", "unlock"]


def test_the_command_has_nothing_to_record_when_every_session_ended() -> None:
    base = Base(session(end()))
    assert constate(base) == ()
    assert base.ends == []
    assert base.done[-1] == "unlock"


def test_the_command_never_declares_a_living_session_dead() -> None:
    base = Base(session(None))
    base.failing["lock"] = SessionBusyError("une session est en cours")
    with pytest.raises(SessionBusyError):
        constate(base)
    assert base.ends == []


def test_a_mandate_signed_before_the_end_was_recorded_is_refused_and_one_signed_after_passes() -> None:
    """Constater, signer, enregistrer, démarrer : l'ordre du propriétaire."""
    first = Base(session(None))
    constate(first)
    [(_, written)] = first.ends
    past, later = session(written), NOW + timedelta(hours=1)
    for signed_at, passes in ((NOW - timedelta(minutes=1), False), (NOW + timedelta(minutes=1), True)):
        base = Base(past, mandate=approved(signed_at, NOW + timedelta(minutes=2)))
        if passes:
            assert start_session(base, NEXT, clock=FixedClock(later), keyring=ring_of())
        else:
            with pytest.raises(StartRefusedError):
                start_session(base, NEXT, clock=FixedClock(later), keyring=ring_of())
