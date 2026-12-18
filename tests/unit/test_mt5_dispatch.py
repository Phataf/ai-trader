"""Machine à états d'une commande et envoi (jalon 1.7.1 ; ``docs/contracts/README.md``, AC1-12).

Une commande n'est envoyée qu'une fois, après l'écriture de ``SENDING``. Un envoi qui ajoute du risque relit l'arrêt
d'urgence juste avant l'appel, et tout doute le refuse ; une réduction ou une fermeture ne le lit jamais. Courtier
factice, aucun terminal.
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from itertools import product

import pytest

from tests.dispatch_support import (
    ENTRIES,
    REDUCTIONS,
    Answer,
    Command,
    ConflictError,
    StopReading,
    World,
    cancelling,
    closing,
    entry,
    moving_stop,
    partial_closing,
    pending_entry,
)
from tests.modification_support import no_previous_modification
from traderia.core.contracts.enums import CommandStatus, KillSwitchLevel
from traderia.core.ports import BrokerDisconnectedError, BrokerTradeResult, TradeRetcode
from traderia.mt5.dispatch import Dispatcher, TransitionError, adds_risk, check_transition, sent_status, settled_status
from traderia.mt5.reconcile import ReconcileStatus

pytestmark = pytest.mark.unit

S = CommandStatus
NONE, PAUSE, CLOSE = KillSwitchLevel.NONE, KillSwitchLevel.PAUSE_ENTRIES, KillSwitchLevel.CLOSE_ALL_AND_LOCK
DIAGRAM = {
    S.PENDING: {S.SENDING, S.EXPIRED, S.CANCELLED, S.REJECTED},
    S.SENDING: {S.SENT, S.FILLED, S.PARTIALLY_FILLED, S.REJECTED, S.UNKNOWN},
    S.UNKNOWN: {S.FILLED, S.SENT, S.FAILED, S.PARTIALLY_FILLED},  # ADR 0045 : partiel définitif relu
}
REFUSING: tuple[StopReading, ...] = (PAUSE, CLOSE, None, OSError)


def dispatcher(world: World) -> Dispatcher:
    return Dispatcher(
        journal=world,
        verify=world.verify,
        prepare=world.prepare,
        entry_doubts=world.entry_doubts,
        stop_move_unknown=world.stop_move_unknown,
        stop_state=world.stop_state,
        clock=world.clock,
        modifications=no_previous_modification(),
    )


# --- transitions ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("before", "after"), list(product(S, S)))
def test_only_the_transitions_of_the_diagram_are_allowed(before: CommandStatus, after: CommandStatus) -> None:
    if after in DIAGRAM.get(before, set()):
        check_transition(before, after)
        return
    with pytest.raises(TransitionError):
        check_transition(before, after)


# --- ce qui ajoute du risque ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("make", ENTRIES)
def test_every_order_command_adds_risk(make: Callable[[], Command]) -> None:
    assert adds_risk(make())


@pytest.mark.parametrize("make", REDUCTIONS)
def test_no_management_command_adds_risk(make: Callable[[], Command]) -> None:
    assert not adds_risk(make())


# --- réponse du courtier --------------------------------------------------------------------------------------------


def result(
    code: TradeRetcode | int, volume: str | None = None, price: str | None = None, order: int | None = 1
) -> BrokerTradeResult:
    return BrokerTradeResult(
        retcode=int(code),
        order_ticket=order,
        volume=Decimal(volume) if volume else None,
        price=Decimal(price) if price else None,
    )


@pytest.mark.parametrize(
    ("make", "answer", "expected"),
    [
        (entry, result(TradeRetcode.DONE, "0.01", "4550"), S.FILLED),
        (closing, result(TradeRetcode.DONE, "0.02", "4550"), S.FILLED),
        (partial_closing, result(TradeRetcode.DONE, "0.01", "4550"), S.FILLED),
        (closing, result(TradeRetcode.DONE_PARTIAL, "0.01", "4550"), S.PARTIALLY_FILLED),
        (entry, result(TradeRetcode.PLACED), S.SENT),  # enregistré, pas encore exécuté
        (pending_entry, result(TradeRetcode.PLACED), S.SENT),
        (pending_entry, result(TradeRetcode.DONE), S.SENT),
        (moving_stop, result(TradeRetcode.DONE), S.SENT),  # accepté ; rien n'est exécuté
        (cancelling, result(TradeRetcode.DONE), S.SENT),
        (entry, result(TradeRetcode.REJECT), S.REJECTED),
        (closing, result(TradeRetcode.MARKET_CLOSED), S.REJECTED),
        # tout ce qui n'est pas certain est inconnu
        (entry, result(TradeRetcode.TIMEOUT), S.UNKNOWN),
        (entry, result(TradeRetcode.CONNECTION), S.UNKNOWN),
        (entry, result(99999), S.UNKNOWN),
        (entry, result(TradeRetcode.DONE), S.UNKNOWN),  # exécution annoncée sans prix ni volume
        (entry, result(TradeRetcode.DONE, "0.01"), S.UNKNOWN),
        (closing, result(TradeRetcode.DONE, "0.01", "4550"), S.UNKNOWN),  # volume inférieur à la demande
        (entry, result(TradeRetcode.DONE, "0.02", "4550"), S.UNKNOWN),  # volume supérieur à la demande
        (closing, result(TradeRetcode.DONE_PARTIAL, "0.02", "4550"), S.UNKNOWN),  # « partiel » mais complet
    ],
)
def test_status_after_an_answer(
    make: Callable[[], Command], answer: BrokerTradeResult, expected: CommandStatus
) -> None:
    assert sent_status(make(), answer) is expected


# --- réconciliation -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("found", "expected"),
    [
        (ReconcileStatus.FILLED, S.FILLED),
        (ReconcileStatus.PENDING, S.SENT),
        (ReconcileStatus.NOT_EXECUTED, S.FAILED),
        (ReconcileStatus.INCOMPLETE, S.UNKNOWN),
        (ReconcileStatus.PROBABLE, S.UNKNOWN),
        (ReconcileStatus.NO_TRACE, S.UNKNOWN),  # jamais une preuve de non-transmission
        (ReconcileStatus.AMBIGUOUS, S.UNKNOWN),
        # Un statut seul ne dit pas si le reliquat est clos : la commande reste UNKNOWN, donc bloquante (ADR 0045).
        # Le résultat complet décide (tests/unit/test_mt5_partial_remainder.py).
        (ReconcileStatus.PARTIALLY_FILLED, S.UNKNOWN),
    ],
)
def test_status_after_reconciliation(found: ReconcileStatus, expected: CommandStatus) -> None:
    assert settled_status(found) is expected
    world = World(entry(), status=S.UNKNOWN)
    assert dispatcher(world).settle(world.command, found) is expected
    assert world.current is expected and world.sends == 0


def test_every_reconciliation_status_is_handled() -> None:
    assert {settled_status(found) for found in ReconcileStatus} <= DIAGRAM[S.UNKNOWN] | {S.UNKNOWN}


@pytest.mark.parametrize("found", list(ReconcileStatus))
@pytest.mark.parametrize("make", [moving_stop, cancelling])
def test_fills_never_settle_a_command_that_executes_nothing(
    make: Callable[[], Command], found: ReconcileStatus
) -> None:
    # la réconciliation cherche des exécutions : elle ne prouve ni un stop déplacé ni un ordre annulé (jalon 1.7.2)
    world = World(make(), status=S.UNKNOWN)
    assert dispatcher(world).settle(world.command, found) is S.UNKNOWN
    assert world.moves == []


@pytest.mark.parametrize("status", [s for s in S if s is not S.UNKNOWN])
def test_only_an_unknown_command_is_settled(status: CommandStatus) -> None:
    world = World(entry(), status=status)
    with pytest.raises(TransitionError):
        dispatcher(world).settle(world.command, ReconcileStatus.FILLED)
    assert world.current is status


# --- envoi ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("make", ENTRIES)
def test_an_entry_reads_the_stop_as_the_very_last_step_before_the_send(make: Callable[[], Command]) -> None:
    world = World(make())
    final = dispatcher(world).dispatch(world.command)
    assert final is world.current and world.sends == 1
    at = world.events.index("send")
    assert world.events[at - 1] == "stop:NONE"
    assert "move:SENDING" in world.events[: at - 1]


@pytest.mark.parametrize("reading", REFUSING)
@pytest.mark.parametrize("make", ENTRIES)
def test_a_stop_or_any_doubt_cancels_an_entry(make: Callable[[], Command], reading: StopReading) -> None:
    world = World(make(), stops=(reading,))
    assert dispatcher(world).dispatch(world.command) is S.CANCELLED
    assert world.sends == 0 and world.moves == [(S.PENDING, S.CANCELLED)]


@pytest.mark.parametrize("reading", REFUSING)
@pytest.mark.parametrize("make", ENTRIES)
def test_a_stop_set_while_sending_is_written_still_prevents_the_send(
    make: Callable[[], Command], reading: StopReading
) -> None:
    # l'arrêt arrive après la première lecture : seule la seconde, après l'écriture de SENDING, peut le voir
    world = World(make(), stops=(NONE, reading))
    assert dispatcher(world).dispatch(world.command) is S.REJECTED  # certain : rien n'a été transmis
    assert world.sends == 0 and world.moves == [(S.PENDING, S.SENDING), (S.SENDING, S.REJECTED)]


@pytest.mark.parametrize("reading", REFUSING)
@pytest.mark.parametrize("make", REDUCTIONS)
def test_a_reduction_never_reads_the_stop(make: Callable[[], Command], reading: StopReading) -> None:
    world = World(make(), stops=(reading,))
    dispatcher(world).dispatch(world.command)
    assert world.sends == 1 and not [e for e in world.events if e.startswith("stop:")]


@pytest.mark.parametrize("make", [*ENTRIES, *REDUCTIONS])
def test_an_expired_command_is_never_sent(make: Callable[[], Command]) -> None:
    world = World(make())
    world.clock.advance(30)  # échéance atteinte : expires_at est exclu
    assert dispatcher(world).dispatch(world.command) is S.EXPIRED
    assert world.sends == 0 and world.moves == [(S.PENDING, S.EXPIRED)]


@pytest.mark.parametrize("make", [*ENTRIES, *REDUCTIONS])
def test_a_command_that_expires_while_sending_is_written_is_not_sent(make: Callable[[], Command]) -> None:
    world = World(make())

    def slow_write(after: CommandStatus) -> None:
        if after is S.SENDING:
            world.clock.advance(30)

    world.on_move = slow_write
    assert dispatcher(world).dispatch(world.command) is S.REJECTED
    assert world.sends == 0


@pytest.mark.parametrize("reading", REFUSING)
@pytest.mark.parametrize("make", ENTRIES)
def test_a_stop_set_during_a_slow_check_prevents_the_send(make: Callable[[], Command], reading: StopReading) -> None:
    world = World(make())

    def slow_check() -> None:
        world.clock.advance(20)  # order_check et attente du quota ; la commande reste valable
        world.set_stop(reading)

    world.on_prepare = slow_check
    assert dispatcher(world).dispatch(world.command) is S.REJECTED
    assert world.sends == 0


@pytest.mark.parametrize("make", [*ENTRIES, *REDUCTIONS])
def test_a_command_that_expires_during_a_slow_check_is_not_sent(make: Callable[[], Command]) -> None:
    world = World(make())
    world.on_prepare = lambda: world.clock.advance(30)
    assert dispatcher(world).dispatch(world.command) is S.EXPIRED
    assert world.sends == 0 and world.moves == [(S.PENDING, S.EXPIRED)]


@pytest.mark.parametrize("make", [*ENTRIES, *REDUCTIONS])
def test_every_slow_step_comes_before_sending_is_written(make: Callable[[], Command]) -> None:
    world = World(make())
    dispatcher(world).dispatch(world.command)
    sending = world.events.index("move:SENDING")
    assert world.events.index("prepare") < sending
    between = world.events[sending + 1 : world.events.index("send")]
    assert between == (["doubts", "stop:NONE"] if adds_risk(world.command) else [])


@pytest.mark.parametrize("error", [BrokerDisconnectedError, ValueError])
@pytest.mark.parametrize("make", [entry, closing])
def test_a_failed_preparation_is_a_certain_refusal(make: Callable[[], Command], error: type[Exception]) -> None:
    world = World(make())

    def refuse() -> None:
        raise error("vérification refusée")

    world.on_prepare = refuse
    assert dispatcher(world).dispatch(world.command) is S.REJECTED
    assert world.sends == 0 and world.moves == [(S.PENDING, S.REJECTED)]


@pytest.mark.parametrize("status", [None, *(s for s in S if s is not S.PENDING)])
def test_only_a_pending_command_is_dispatched(status: CommandStatus | None) -> None:
    world = World(entry(), status=status)
    with pytest.raises(TransitionError):
        dispatcher(world).dispatch(world.command)
    assert world.sends == 0 and world.moves == []


def test_a_command_is_dispatched_only_once() -> None:
    world = World(closing())
    worker = dispatcher(world)
    worker.dispatch(world.command)
    with pytest.raises(TransitionError):
        worker.dispatch(world.command)
    assert world.sends == 1


def test_losing_the_race_for_sending_means_no_send() -> None:
    world = World(closing())
    honest = world.status

    def other_worker_first(command_id: object) -> CommandStatus | None:
        seen = honest(world.command.command_id)
        world.states[world.command.command_id] = S.SENDING  # un autre processus vient de la prendre
        return seen

    world.status = other_worker_first  # type: ignore[method-assign]
    with pytest.raises(ConflictError):
        dispatcher(world).dispatch(world.command)
    assert world.sends == 0


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (Answer.DONE, S.FILLED),
        (Answer.PARTIAL, S.PARTIALLY_FILLED),
        (Answer.REFUSED, S.REJECTED),
        (Answer.DISCONNECTED, S.REJECTED),  # garantie du port : rien n'a été transmis
        (Answer.LOST_EXECUTED, S.UNKNOWN),
        (Answer.LOST_NOTHING, S.UNKNOWN),
        (Answer.TIMEOUT_EXECUTED, S.UNKNOWN),
        (Answer.BUG_EXECUTED, S.UNKNOWN),
    ],
)
def test_the_recorded_status_tells_what_is_certain(answer: Answer, expected: CommandStatus) -> None:
    world = World(entry(), answer)
    assert dispatcher(world).dispatch(world.command) is expected
    assert world.current is expected


# --- contrôles avant l'envoi (jalon 1.7.2) ---------------------------------------------------------------------------


@pytest.mark.parametrize("make", [*ENTRIES, *REDUCTIONS])
def test_a_command_that_fails_verification_is_rejected_before_anything_else(make: Callable[[], Command]) -> None:
    world = World(make())
    world.refusals = ("SIGNATURE_INVALID",)
    assert dispatcher(world).dispatch(world.command) is S.REJECTED
    assert world.sends == 0 and "prepare" not in world.events
    assert world.moves == [(S.PENDING, S.REJECTED)] and "SIGNATURE_INVALID" in world.reasons[0]


@pytest.mark.parametrize("make", [*ENTRIES, *REDUCTIONS])
def test_the_account_is_verified_again_after_the_slow_steps(make: Callable[[], Command]) -> None:
    # le compte peut être changé à la main dans le terminal pendant l'attente du quota
    world = World(make())

    def account_changed() -> None:
        world.refusals = ("ACCOUNT_LOGIN_MISMATCH",)

    world.on_prepare = account_changed
    assert dispatcher(world).dispatch(world.command) is S.REJECTED
    assert world.sends == 0 and world.moves == [(S.PENDING, S.REJECTED)]
    assert "ACCOUNT_LOGIN_MISMATCH" in world.reasons[-1]


@pytest.mark.parametrize("make", [entry, closing])
def test_an_impossible_verification_is_a_refusal(make: Callable[[], Command]) -> None:
    world = World(make())

    def mute(sent: Command) -> tuple[str, ...]:
        raise BrokerDisconnectedError("terminal muet")

    world.verify = mute  # type: ignore[method-assign]
    assert dispatcher(world).dispatch(world.command) is S.REJECTED
    assert world.sends == 0 and world.reasons[-1].strip()


@pytest.mark.parametrize("doubts", [("gardien silencieux",), OSError])
@pytest.mark.parametrize("make", ENTRIES)
def test_any_doubt_about_the_guardian_cancels_an_entry(
    make: Callable[[], Command], doubts: tuple[str, ...] | type[Exception]
) -> None:
    world = World(make())
    world.doubts = doubts
    assert dispatcher(world).dispatch(world.command) is S.CANCELLED
    assert world.sends == 0 and world.moves == [(S.PENDING, S.CANCELLED)]


@pytest.mark.parametrize("make", ENTRIES)
def test_a_doubt_that_appears_while_sending_is_written_prevents_the_send(make: Callable[[], Command]) -> None:
    world = World(make())

    def guardian_stops(after: CommandStatus) -> None:
        if after is S.SENDING:
            world.doubts = ("gardien silencieux",)

    world.on_move = guardian_stops
    assert dispatcher(world).dispatch(world.command) is S.REJECTED
    assert world.sends == 0 and "gardien silencieux" in world.reasons[-1]


@pytest.mark.parametrize("make", REDUCTIONS)
def test_a_reduction_never_asks_about_the_guardian(make: Callable[[], Command]) -> None:
    world = World(make())
    world.doubts = OSError
    dispatcher(world).dispatch(world.command)
    assert world.sends == 1 and "doubts" not in world.events


@pytest.mark.parametrize("unknown", [{555}, OSError])
def test_a_second_stop_move_waits_for_the_first(unknown: set[int] | type[Exception]) -> None:
    # deux demandes en vol : la première, en retard, élargirait le stop posé par la seconde
    world = World(moving_stop())
    world.unknown_stop_moves = unknown
    assert dispatcher(world).dispatch(world.command) is S.CANCELLED
    assert world.sends == 0 and world.reasons[-1].strip()


def test_a_stop_move_that_becomes_unknown_during_the_slow_steps_holds_the_next_one() -> None:
    world = World(moving_stop())

    def first_is_lost() -> None:
        world.unknown_stop_moves = {555}

    world.on_prepare = first_is_lost
    assert dispatcher(world).dispatch(world.command) is S.REJECTED
    assert world.sends == 0


def test_the_stop_of_another_position_is_free() -> None:
    world = World(moving_stop())
    world.unknown_stop_moves = {556}
    assert dispatcher(world).dispatch(world.command) is S.SENT


@pytest.mark.parametrize("unknown", [{555}, OSError])
@pytest.mark.parametrize("make", [closing, partial_closing, cancelling])
def test_an_unknown_stop_move_never_holds_an_exit(
    make: Callable[[], Command], unknown: set[int] | type[Exception]
) -> None:
    world = World(make())
    world.unknown_stop_moves = unknown
    dispatcher(world).dispatch(world.command)
    assert world.sends == 1


@pytest.mark.parametrize("make", [entry, closing])
def test_every_refusal_is_recorded_with_its_reason(make: Callable[[], Command]) -> None:
    """Le service de contrôle lit ce motif dans le journal durable : il doit survivre à un arrêt du processus."""

    def late(world: World) -> None:
        world.clock.advance(30)

    def no_quota(world: World) -> None:
        def refuse() -> None:
            raise BrokerDisconnectedError("quota indisponible")

        world.on_prepare = refuse

    def forged(world: World) -> None:
        world.refusals = ("SIGNATURE_INVALID",)

    for hinder in (late, no_quota, forged):
        world = World(make())
        hinder(world)
        dispatcher(world).dispatch(world.command)
        assert world.sends == 0 and world.reasons[-1].strip(), hinder.__name__
    refused = World(make(), Answer.REFUSED)
    dispatcher(refused).dispatch(refused.command)
    assert str(int(TradeRetcode.REJECT)) in refused.reasons[-1]


def test_the_text_of_an_unexpected_exception_is_never_recorded() -> None:
    # les messages du port sont sûrs ; celui d'une autre bibliothèque pourrait citer la demande
    world = World(closing())

    def leak() -> None:
        raise ValueError("login=12345678")

    world.on_prepare = leak
    dispatcher(world).dispatch(world.command)
    assert "12345678" not in world.reasons[-1] and "ValueError" in world.reasons[-1]


# --- redémarrage ----------------------------------------------------------------------------------------------------


def test_a_command_found_in_sending_becomes_unknown_and_is_not_sent() -> None:
    world = World(closing(), status=S.SENDING)
    assert dispatcher(world).recover(world.command.command_id) is S.UNKNOWN
    assert world.sends == 0 and world.moves == [(S.SENDING, S.UNKNOWN)]


@pytest.mark.parametrize("status", [s for s in S if s is not S.SENDING])
def test_recovery_leaves_every_other_status_alone(status: CommandStatus) -> None:
    world = World(closing(), status=status)
    assert dispatcher(world).recover(world.command.command_id) is status
    assert world.moves == [] and world.sends == 0
