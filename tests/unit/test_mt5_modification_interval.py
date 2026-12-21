"""AC1-18 : au plus une modification par position toutes les 10 s (note de conception v2, approuvée par la coordination
le 18/12 ; arbitrages du propriétaire du 17/12 à 23:51).

- Une modification est un déplacement de stop (``MOVE_STOP``). Une fermeture, une réduction ou une annulation ne lit
  rien de cette règle et ne prend jamais son verrou.
- L'intervalle vient de la politique signée (``modification_min_interval_seconds_per_position``) ; absente, nulle,
  négative ou illisible, elle refuse le déplacement.
- L'instant de la dernière modification se lit dans le journal (dernier ``SENDING`` d'un ``MOVE_STOP`` du même compte
  et de la même position). Une lecture indisponible ou incohérente refuse : jamais d'autorisation après 10 s.
- La règle se lit avant la préparation, puis sous un verrou par (compte, position) juste avant ``SENDING``, puis après
  ``SENDING`` et avant tout appel au courtier. Deux modifications simultanées : une seule passe.
- Un refus porte son motif ; rien n'est jamais renvoyé.

Journal partagé factice ; aucun terminal.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
import yaml

from tests.dispatch_support import Answer, World, cancelling, closing, partial_closing
from tests.factories import NOW, management
from tests.mt5_support import COMPLIANCE, policy
from traderia.core.contracts import KillSwitchState, ManagementCommand, RateLimitPolicy
from traderia.core.contracts.enums import CommandStatus, KillSwitchLevel, ManagementAction
from traderia.core.ports import BrokerOutcomeUnknownError, BrokerTradeResult, FixedClock, TradeRetcode
from traderia.mt5.dispatch import Command, Dispatcher
from traderia.mt5.modifications import Modifications, modification_interval

pytestmark = pytest.mark.unit

S = CommandStatus
TICKET = 555
EXITS: tuple[Callable[[], ManagementCommand], ...] = (closing, partial_closing, cancelling)


class ConflictError(Exception):
    pass


class Ledger:
    """Journal durable partagé par plusieurs commandes, et lecture de l'instant de la dernière modification."""

    def __init__(self) -> None:
        self.clock = FixedClock(NOW)
        self.states: dict[UUID, CommandStatus] = {}
        self.commands: dict[UUID, Command] = {}
        self.reasons: dict[UUID, str] = {}
        self.sendings: list[tuple[UUID, datetime]] = []
        self.sends = 0
        self.reads = 0
        self.answer = Answer.DONE
        self.on_prepare: Callable[[], None] = lambda: None
        self._lock = threading.Lock()

    def add(self, command: Command) -> Command:
        self.states[command.command_id] = S.PENDING
        self.commands[command.command_id] = command
        return command

    def status(self, command_id: UUID) -> CommandStatus | None:
        return self.states.get(command_id)

    def move(self, command_id: UUID, before: CommandStatus, after: CommandStatus, reason: str) -> None:
        with self._lock:
            if self.states.get(command_id) is not before:
                raise ConflictError
            self.states[command_id] = after
            self.reasons[command_id] = reason
            if after is S.SENDING:
                self.sendings.append((command_id, self.clock.now()))

    def last_stop_move(self, account_ref: str, position_ticket: int, excluding: UUID) -> datetime | None:
        self.reads += 1
        found = [
            at
            for command_id, at in self.sendings
            if command_id != excluding
            and isinstance(sent := self.commands[command_id], ManagementCommand)
            and sent.action is ManagementAction.MOVE_STOP
            and sent.account_ref == account_ref
            and sent.position_ticket == position_ticket
        ]
        return max(found, default=None)

    def prepare(self, command: Command) -> Callable[[], BrokerTradeResult]:
        self.on_prepare()
        return self.send

    def send(self) -> BrokerTradeResult:
        self.sends += 1
        if self.answer is Answer.LOST_EXECUTED:
            raise BrokerOutcomeUnknownError("réponse perdue")
        return BrokerTradeResult(retcode=int(TradeRetcode.DONE), order_ticket=1)


def entry_doubts_never_read(account_ref: str) -> tuple[str, ...]:
    """Un déplacement de stop ne lit jamais le contrôle d'entrée (``Dispatcher._hindrance``). ``pytest.fail`` ne
    dérive pas d'``Exception`` : il traverse le ``except Exception`` du répartiteur et fait échouer le test."""
    pytest.fail(f"contrôle d'entrée lu pour un déplacement de stop ({account_ref})")


def gateway(ledger: Ledger, modifications: Modifications | None = None) -> Dispatcher:
    return Dispatcher(
        journal=ledger,
        verify=lambda command: (),
        prepare=ledger.prepare,
        entry_doubts=entry_doubts_never_read,
        stop_move_unknown=lambda position_ticket: False,
        stop_state=lambda account_ref: KillSwitchState(level=KillSwitchLevel.NONE, since=NOW),
        clock=ledger.clock,
        modifications=modifications or signed(ledger),
    )


def signed(ledger: Ledger, read: Callable[..., datetime | None] | None = None) -> Modifications:
    return Modifications(interval=modification_interval(policy()), last_stop_move=read or ledger.last_stop_move)


def move(ledger: Ledger, **over: Any) -> ManagementCommand:
    command = management(**over)
    ledger.add(command)
    return command


# --- l'intervalle signé


def test_the_interval_is_read_from_the_signed_policy() -> None:
    assert modification_interval(policy()) == timedelta(seconds=10)


def _raw_policy() -> dict[str, Any]:
    raw: dict[str, Any] = yaml.safe_load(COMPLIANCE.read_text(encoding="utf-8"))["compliance"]
    return raw


def _absent() -> RateLimitPolicy:
    raw = _raw_policy()
    del raw["modification_min_interval_seconds_per_position"]
    return RateLimitPolicy.model_validate(raw)  # le contrat mettrait 10 en silence : absente, elle refuse


def _forced(value: object) -> RateLimitPolicy:
    """Politique abîmée après sa validation : la règle ne croit pas la valeur pour autant."""
    return policy().model_copy(update={"modification_min_interval_seconds_per_position": value})


@pytest.mark.parametrize(
    "make",
    [
        _absent,
        lambda: _forced(0),
        lambda: _forced(-10),
        lambda: _forced("10"),
        lambda: _forced(10.0),
        lambda: _forced(True),
        lambda: _forced(None),
        lambda: None,
    ],
    ids=["absent", "zero", "negative", "text", "float", "bool", "none", "unreadable"],
)
def test_an_unreadable_interval_refuses_every_stop_move(make: Callable[[], RateLimitPolicy | None]) -> None:
    assert modification_interval(make()) is None
    ledger = Ledger()
    first = move(ledger)
    modifications = Modifications(interval=modification_interval(make()), last_stop_move=ledger.last_stop_move)
    assert gateway(ledger, modifications).dispatch(first) is S.CANCELLED
    assert "intervalle" in ledger.reasons[first.command_id]
    assert ledger.sends == 0


# --- une modification par position toutes les 10 s


def test_a_second_stop_move_within_10_s_is_cancelled_at_10_s_it_leaves() -> None:
    ledger = Ledger()
    assert gateway(ledger).dispatch(move(ledger)) is S.SENT
    ledger.clock.advance(9.999)
    early = move(ledger)
    assert gateway(ledger).dispatch(early) is S.CANCELLED
    assert ledger.reasons[early.command_id] == "modification de la même position il y a moins de 10 s"
    ledger.clock.advance(0.001)
    assert gateway(ledger).dispatch(move(ledger)) is S.SENT
    assert ledger.sends == 2  # jamais renvoyée


def test_another_position_or_another_account_is_free() -> None:
    ledger = Ledger()
    assert gateway(ledger).dispatch(move(ledger)) is S.SENT
    assert gateway(ledger).dispatch(move(ledger, position_ticket=TICKET + 1)) is S.SENT
    assert gateway(ledger).dispatch(move(ledger, account_ref="xm-demo-b")) is S.SENT


def test_a_stop_move_with_an_unknown_outcome_counts_from_its_sending() -> None:
    ledger = Ledger()
    ledger.answer = Answer.LOST_EXECUTED
    assert gateway(ledger).dispatch(move(ledger)) is S.UNKNOWN
    ledger.answer = Answer.DONE
    ledger.clock.advance(5)
    assert gateway(ledger).dispatch(move(ledger)) is S.CANCELLED


def test_the_rule_holds_after_a_restart() -> None:
    """Un nouveau processus, de nouveaux verrous : l'instant se relit dans le journal."""
    ledger = Ledger()
    assert gateway(ledger).dispatch(move(ledger)) is S.SENT
    ledger.clock.advance(3)
    assert gateway(ledger, signed(ledger)).dispatch(move(ledger)) is S.CANCELLED


# --- lectures défaillantes : refus, jamais d'autorisation après 10 s


def _unreadable(*_: object) -> datetime | None:
    raise OSError("journal indisponible")


@pytest.mark.parametrize(
    ("reading", "reason"),
    [
        (_unreadable, "illisible"),
        (lambda *_: NOW + timedelta(seconds=1), "incohérent"),  # instant futur, ou horloge reculée
        (lambda *_: NOW.replace(tzinfo=None), "incohérent"),  # sans fuseau
        (lambda *_: "2026-12-18T00:00:00Z", "incohérent"),  # pas un instant
    ],
    ids=["unavailable", "future", "naive", "not-an-instant"],
)
def test_a_failed_or_incoherent_reading_refuses(reading: Callable[..., Any], reason: str) -> None:
    ledger = Ledger()
    first = move(ledger)
    assert gateway(ledger, signed(ledger, reading)).dispatch(first) is S.CANCELLED
    assert reason in ledger.reasons[first.command_id]
    assert ledger.sends == 0


def test_the_third_reading_comes_after_sending_and_before_any_call() -> None:
    """Une modification apparue entre le verrou et la relecture : ``REJECTED``, car rien n'est parti."""
    ledger = Ledger()
    first = move(ledger)
    readings = iter([None, None, NOW])

    def read(*_: object) -> datetime | None:
        ledger.reads += 1
        return next(readings)

    assert gateway(ledger, signed(ledger, read)).dispatch(first) is S.REJECTED
    assert ledger.reads == 3
    assert ledger.sends == 0
    assert "moins de 10 s" in ledger.reasons[first.command_id]


def test_once_the_request_may_have_left_the_outcome_is_unknown_never_rejected() -> None:
    ledger = Ledger()
    ledger.answer = Answer.LOST_EXECUTED
    first = move(ledger)
    assert gateway(ledger).dispatch(first) is S.UNKNOWN
    assert ledger.sends == 1


# --- concurrence


def test_two_simultaneous_stop_moves_of_one_position_only_one_leaves() -> None:
    ledger = Ledger()
    modifications = signed(ledger)
    first, second = move(ledger), move(ledger)
    both_prepared = threading.Barrier(2, timeout=5)

    def meet() -> None:  # chacune a passé la première lecture avant que l'autre écrive SENDING
        both_prepared.wait()

    ledger.on_prepare = meet
    results: dict[UUID, CommandStatus] = {}

    def run(command: ManagementCommand) -> None:
        results[command.command_id] = gateway(ledger, modifications).dispatch(command)

    threads = [threading.Thread(target=run, args=(c,)) for c in (first, second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert sorted(results.values()) == sorted([S.SENT, S.CANCELLED])
    assert ledger.sends == 1


# --- sorties protectrices : jamais retardées


@pytest.mark.parametrize("make", EXITS)
def test_an_exit_never_waits_for_the_lock_nor_reads_the_rule(make: Callable[[], ManagementCommand]) -> None:
    """Le verrou de la position est tenu par un autre fil, la lecture de l'instant est en panne, une modification vient
    de partir : la sortie passe quand même, sans rien lire."""
    world = World(make())
    calls: list[str] = []

    def broken(*_: object) -> datetime | None:
        calls.append("read")
        raise OSError("journal indisponible")

    modifications = Modifications(interval=modification_interval(policy()), last_stop_move=broken)
    dispatcher = Dispatcher(
        journal=world,
        verify=world.verify,
        prepare=world.prepare,
        entry_doubts=world.entry_doubts,
        stop_move_unknown=world.stop_move_unknown,
        stop_state=world.stop_state,
        clock=world.clock,
        modifications=modifications,
    )
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with modifications.lock(world.command.account_ref, TICKET):
            held.set()
            release.wait(timeout=10)

    holder = threading.Thread(target=hold)
    holder.start()
    assert held.wait(timeout=5)
    try:
        done: list[CommandStatus] = []
        runner = threading.Thread(target=lambda: done.append(dispatcher.dispatch(world.command)))
        runner.start()
        runner.join(timeout=5)
        assert not runner.is_alive(), "la sortie a attendu le verrou"
        assert done and done[0] in {S.FILLED, S.SENT}
    finally:
        release.set()
        holder.join(timeout=5)
    assert calls == []


def test_the_lock_is_per_account_and_position() -> None:
    modifications = signed(Ledger())
    assert modifications.lock("xm-demo-a", TICKET) is modifications.lock("xm-demo-a", TICKET)
    assert modifications.lock("xm-demo-a", TICKET) is not modifications.lock("xm-demo-a", TICKET + 1)
    assert modifications.lock("xm-demo-a", TICKET) is not modifications.lock("xm-demo-b", TICKET)


def test_a_reading_at_the_same_instant_is_not_ten_seconds() -> None:
    ledger = Ledger()
    assert gateway(ledger).dispatch(move(ledger)) is S.SENT
    assert gateway(ledger).dispatch(move(ledger)) is S.CANCELLED  # même instant : intervalle nul
