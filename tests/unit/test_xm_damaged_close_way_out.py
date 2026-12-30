"""Le service XM entier : sortir d'une fermeture envoyée dont le texte s'est abîmé en base (ADR 0045, amendement 1).

- Le courtier en garde une trace entière : l'issue s'écrit, et la position, si elle est encore là, part une seule fois.
- Au moindre doute : rien ne part, et l'alerte nomme la position au journal jusqu'à ce qu'un fait lu la libère.

Seule la boucle assemblée agit. Banc de ``test_xm_damaged_close_line``, avec les deux lectures que le service reçoit de
la base. Courtier factice, tous les prix sont inventés. Résultat ``SIMULATED``, qui ne mesure rien.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from itertools import pairwise
from pathlib import Path as FsPath
from typing import Any
from uuid import UUID

import pytest

from tests.fake_broker_support import FX
from tests.lost_close_support import audit_lines
from tests.unit.test_xm_assembly import ENOUGH, PASS, STOP, Sent, of_the_session, sent
from tests.unit.test_xm_damaged_close_line import DAMAGED, REASON, RESTORED, DamagedService, DamagedWorld, lost
from traderia.control import exit_issuance
from traderia.control_service.damaged_closes import FREE, HELD
from traderia.control_service.xm_loop import XmState
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import (
    BrokerError,
    BrokerOrderType,
    BrokerPosition,
    BrokerRequest,
    DealReasonRaw,
    FillingPolicy,
    OrderState,
)
from traderia.mt5.fake_broker import FakeBroker, PartialFill
from traderia.runtime.xm_assembly import ControlSide
from traderia.storage.db.lost_closes import CommandLine, LostClose, lost_close
from traderia.storage.db.records import DamagedClose, RecordError

pytestmark = pytest.mark.unit
__all__ = ["sent"]  # le montage du banc

S, D = CommandStatus, Decimal
FOUR, ONE = D("0.04"), D("0.01")
NOT_COMPARED = "volume signé perdu"
RESTARTED = pytest.mark.parametrize("restarted", [False, True], ids=["meme-service", "apres-redemarrage"])


class LostWorld(DamagedWorld):
    def __init__(self, tmp_path: FsPath) -> None:
        super().__init__(tmp_path)
        self.audit_path = tmp_path / "audit.jsonl"
        self.volume = ONE
        self.damage_unread: Exception | None = None  # la base ne sait pas dire ce qui est abîmé
        self.audit_asked = 0
        self.audit_silent = False  # l'audit ne dit rien de cette fermeture

    def opens(self, stop_loss: Decimal | None = STOP) -> int:
        ticket = super().opens(stop_loss)
        self.broker._positions[ticket].volume = self.volume  # le banc voisin n'ouvre que 0,01
        self.known[-1] = replace(self.known[-1], volume_lots=self.volume)
        return ticket

    def volumes(self) -> dict[int, Decimal]:
        return {one.ticket: one.volume for one in self.broker.positions()}

    def damaged_closes(self, account_ref: str) -> tuple[DamagedClose, ...]:
        of_the_session(account_ref)
        self.ask()
        if self.damage_unread is not None:
            raise self.damage_unread
        return self.base.damaged_closes(account_ref)

    def lost_closes(self, command_id: UUID) -> LostClose | None:
        self.ask()
        self.audit_asked += 1
        if self.audit_silent:
            return None
        [one] = [one for one in self.signed.stored if one.command_id == command_id]
        symbol = self.base.other_symbol or one.symbol
        line = CommandLine(account_ref=one.account_ref, action=one.action.value, symbol=symbol)
        return lost_close(command_id, line, audit_lines(self.audit_path, command_id))


class LostService(DamagedService):
    def _control(self) -> ControlSide:
        assert isinstance(self.world, LostWorld)
        world = self.world
        return replace(super()._control(), damaged_closes=world.damaged_closes, lost_closes=world.lost_closes)

    def _command(self, command_id: UUID) -> Any:
        assert isinstance(self.world, LostWorld)
        if command_id in self.world.base.refused:
            raise ValueError("le contrat refuse ce texte")
        return super()._command(command_id)


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, tmp_path: FsPath) -> LostWorld:
    built = LostWorld(tmp_path)
    monkeypatch.setattr(exit_issuance, "ContractStore", lambda engine: built.base)
    return built


class Case:
    """Une fermeture partie sans réponse, dont le texte s'abîme. Le courtier n'en montre encore rien."""

    def __init__(self, world: LostWorld, sent: Sent, *, restarted: bool) -> None:
        self.world, self.sent = world, sent
        world.volume = FOUR
        self.service = LostService(world)
        self.ticket = lost(world, self.service, sent)
        [self.command_id] = world.moves
        [self.request] = sent.requests
        if restarted:
            self.restart()

    def restart(self) -> None:
        self.world.clock.advance(60)  # le bail du premier service est libre
        self.world.quote()
        self.service = LostService(self.world)

    def executed(self, request: BrokerRequest | None = None, volume: Decimal | None = None) -> None:
        """La demande s'exécute enfin chez le courtier, comme si elle était arrivée en retard."""
        asked = self.request if request is None else request
        if volume is not None:
            self.world.broker.script_send(PartialFill(volume))
            asked = replace(asked, filling=FillingPolicy.IOC)
        self.world.broker.send(asked)
        self.sent.requests.pop()  # ce n'est pas une demande du service

    def refused(self) -> None:
        """Le courtier montre l'ordre, refusé : rien d'exécuté."""
        assert self.request.volume is not None
        order = self.world.broker._new_order(
            symbol=FX,
            order_type=BrokerOrderType.SELL,
            volume=self.request.volume,
            price=D("1.10000"),
            stop_loss=None,
            take_profit=None,
            magic=self.request.magic,
            comment=self.request.comment,
            filling=FillingPolicy.FOK,
            reason=DealReasonRaw.EXPERT,
        )
        order.state, order.volume_current = OrderState.REJECTED, self.request.volume

    @property
    def outcome(self) -> CommandStatus:
        return self.world.moves[self.command_id].status

    def said(self, event: str) -> list[tuple[float, object]]:
        return [(at, line.get("position_tickets")) for at, line in self.service.lines if line["event"] == event]


@pytest.fixture
def case(world: LostWorld, sent: Sent) -> Callable[[bool], Case]:
    return lambda restarted: Case(world, sent, restarted=restarted)


# --- le courtier en garde une trace entière ---------------------------------------------------------------------------


@RESTARTED
def test_a_whole_execution_is_written_and_nothing_more_leaves(case: Callable[[bool], Case], restarted: bool) -> None:
    one = case(restarted)
    one.executed()
    one.service.passes(ENOUGH)
    assert one.outcome is S.FILLED and one.world.volumes() == {}
    assert one.sent.closes() == {one.ticket: 1}


@RESTARTED
def test_a_part_that_stays_open_leaves_once_at_its_reread_volume(case: Callable[[bool], Case], restarted: bool) -> None:
    one = case(restarted)
    one.executed(volume=ONE)
    assert one.world.volumes() == {one.ticket: FOUR - ONE}
    one.service.passes(ENOUGH)
    assert one.outcome is S.PARTIALLY_FILLED and one.world.volumes() == {}
    assert [request.volume for request in one.sent.requests] == [FOUR, FOUR - ONE]


@RESTARTED
def test_a_refusal_the_broker_shows_lets_one_new_close_leave(case: Callable[[bool], Case], restarted: bool) -> None:
    one = case(restarted)
    one.refused()
    one.service.passes(ENOUGH)
    assert one.outcome in {S.REJECTED, S.FAILED} and one.world.volumes() == {}
    assert one.sent.closes() == {one.ticket: 2}


@RESTARTED
def test_the_written_outcome_says_when_the_signed_volume_is_lost(case: Callable[[bool], Case], restarted: bool) -> None:
    """Sans redémarrage, le programme posait déjà la question, volume compris : il le compare."""
    one = case(restarted)
    one.executed()
    one.service.passes(ENOUGH)
    assert (NOT_COMPARED in one.world.moves[one.command_id].reason) is restarted
    assert one.world.audit_asked == restarted


# --- au moindre doute -------------------------------------------------------------------------------------------------


def _no_trace(one: Case) -> None:
    pass


def _erased_comment(one: Case) -> None:
    one.executed(replace(one.request, comment=""), volume=ONE)


def _cut_comment(one: Case) -> None:
    one.executed(replace(one.request, comment=one.request.comment[:-1]), volume=ONE)


def _two_orders(one: Case) -> None:
    one.executed(volume=ONE)
    one.executed(replace(one.request, volume=ONE), volume=ONE)


@pytest.mark.parametrize("trace", [_no_trace, _erased_comment, _cut_comment, _two_orders])
def test_a_doubt_sends_nothing_and_tells_the_position(
    case: Callable[[bool], Case], trace: Callable[[Case], None]
) -> None:
    one = case(True)
    trace(one)
    one.service.passes(3)  # la reprise
    for _ in range(ENOUGH):
        one.service.passes(1)
        assert one.service.made.loop.view.exits_examined  # sinon, le gardien fermerait tout le compte
    assert one.outcome is S.UNKNOWN and one.sent.closes() == {one.ticket: 1}
    assert [tickets for _at, tickets in one.said(HELD)] == [[one.ticket]] and one.said(FREE) == []
    assert one.service.intents.asked == 0


def test_an_audit_that_never_told_this_close_sends_nothing(case: Callable[[bool], Case]) -> None:
    """Même avec un ordre entier chez le courtier : rien ne dit quelle position elle visait."""
    one = case(True)
    one.world.audit_silent = True
    one.executed(volume=ONE)
    one.service.passes(ENOUGH)
    assert one.outcome is S.UNKNOWN and one.sent.closes() == {one.ticket: 1} and one.world.audit_asked == 1


def test_a_line_that_names_another_symbol_sends_nothing(case: Callable[[bool], Case]) -> None:
    """La même main a pu changer la colonne : l'ordre et la position du courtier disent autre chose."""
    one = case(True)
    one.world.base.other_symbol = "AUTRE"
    one.executed(volume=ONE)
    one.service.passes(ENOUGH)
    assert one.outcome is S.UNKNOWN and one.sent.closes() == {one.ticket: 1}


# --- l'alerte de la position retenue ----------------------------------------------------------------------------------


def test_it_is_told_again_every_five_minutes_and_after_a_restart(case: Callable[[bool], Case]) -> None:
    one = case(False)
    one.service.passes(650 // PASS)
    told = [at for at, _tickets in one.said(HELD)]
    assert len(told) == 3 and [later - before for before, later in pairwise(told)] == [300, 300]
    one.restart()
    one.service.passes(5)
    assert [tickets for _at, tickets in one.said(HELD)] == [[one.ticket]]


@RESTARTED
def test_a_text_that_the_contract_refuses_is_never_said_restored(case: Callable[[bool], Case], restarted: bool) -> None:
    """Intact, il ne vient en base que pour sa propre position. Une autre position se ferme pendant ce temps."""
    one = case(False)
    world = one.world
    world.base.refused, world.base.damaged = world.base.damaged, set()
    if restarted:
        one.restart()
    before = len(one.service.lines)  # le premier démarrage, sans rien d'abîmé, écrit les deux fins
    one.service.passes(ENOUGH)
    other = world.opens(stop_loss=None)
    one.service.passes(ENOUGH)
    assert one.sent.closes() == {one.ticket: 1, other: 1}
    events = [line["event"] for _at, line in one.service.lines[before:]]
    assert RESTORED not in events and FREE not in events
    assert events.count(DAMAGED) == 1 and [tickets for _at, tickets in one.said(HELD)] == [[one.ticket]]
    assert REASON in one.service.made.loop._steps.entry_doubts()


def test_a_position_closed_by_hand_ends_the_alert_and_keeps_the_entries_closed(case: Callable[[bool], Case]) -> None:
    one = case(True)
    one.service.passes(ENOUGH)
    assert one.said(FREE) == []
    one.executed(replace(one.request, comment="", magic=0))  # le propriétaire, dans son terminal
    one.service.passes(ENOUGH)
    assert [tickets for _at, tickets in one.said(FREE)] == [[]]
    told = len(one.said(HELD))
    one.service.passes(650 // PASS)
    assert len(one.said(HELD)) == told and one.outcome is S.UNKNOWN and one.service.intents.asked == 0
    assert REASON in one.service.made.loop._steps.entry_doubts()


def test_a_reading_of_the_positions_that_fails_ends_nothing(
    case: Callable[[bool], Case], monkeypatch: pytest.MonkeyPatch
) -> None:
    real, failing = FakeBroker.positions, list[bool]()

    def positions(broker: FakeBroker, **asked: Any) -> tuple[BrokerPosition, ...]:
        if failing:
            raise BrokerError("positions")
        return real(broker, **asked)

    monkeypatch.setattr(FakeBroker, "positions", positions)  # avant l'assemblage : les lectures retiennent leur méthode
    one = case(True)
    one.service.passes(ENOUGH)
    one.executed(replace(one.request, comment="", magic=0))
    failing.append(True)
    one.service.passes(ENOUGH)
    assert one.said(FREE) == [] and not one.service.made.loop.view.exits_examined  # la panne atteint bien le service
    failing.clear()
    one.service.passes(ENOUGH)
    assert len(one.said(FREE)) == 1


def test_a_finished_close_holds_no_position(world: LostWorld, sent: Sent) -> None:
    """Abîmée après sa fin : les entrées restent fermées, mais toutes les positions peuvent partir."""
    service = LostService(world)
    world.opens(stop_loss=None)
    service.passes(ENOUGH)
    world.base.damaged.update(world.moves)
    world.opens()
    second = started(world)
    second.passes(650 // PASS)
    events = [line["event"] for _at, line in second.lines]
    assert HELD not in events and events.count(DAMAGED) == 3
    assert second.intents.asked == 0


# --- au démarrage -----------------------------------------------------------------------------------------------------


def started(world: LostWorld) -> LostService:
    world.clock.advance(60)
    world.quote()
    return LostService(world)


def finished_then_damaged(world: LostWorld) -> None:
    """Une fermeture terminée, plus aucune position, puis sa ligne s'abîme : plus rien ne demande de fermeture."""
    service = LostService(world)
    world.opens(stop_loss=None)
    service.passes(ENOUGH)
    assert service.state is XmState.OPEN and world.volumes() == {}
    world.base.damaged.update(world.moves)


def test_a_damaged_line_is_told_at_the_start_before_any_entry(world: LostWorld, sent: Sent) -> None:
    """Sans demande de fermeture, rien ne la trouvait, et les entrées s'ouvraient."""
    finished_then_damaged(world)
    service = started(world)
    said = service.passes(ENOUGH)
    assert len(said[DAMAGED]) == 1 and service.intents.asked == 0
    assert REASON in service.made.loop._steps.entry_doubts()


def test_a_repair_made_while_the_service_was_stopped_is_told_at_the_start(world: LostWorld, sent: Sent) -> None:
    """Le programme précédent a laissé l'alerte ouverte : sans cette ligne, elle durerait sans fin."""
    finished_then_damaged(world)
    started(world).passes(ENOUGH)
    world.base.damaged.clear()
    service = started(world)
    service.passes(ENOUGH)
    events = [line["event"] for _at, line in service.lines]
    assert events.count(RESTORED) == 1 and DAMAGED not in events
    assert service.state is XmState.OPEN and service.intents.asked > 0


def test_a_repair_made_while_it_runs_ends_the_alert_and_opens_the_entries(world: LostWorld, sent: Sent) -> None:
    """Aucune fermeture n'est demandée : la relecture de chaque minute la voit."""
    finished_then_damaged(world)
    service = started(world)
    service.passes(ENOUGH)
    assert service.intents.asked == 0
    world.base.damaged.clear()
    service.passes(ENOUGH)
    assert [line["event"] for _at, line in service.lines].count(RESTORED) == 1
    assert service.intents.asked > 0 and service.state is XmState.OPEN


def test_a_line_that_breaks_while_it_runs_is_told_without_any_new_close(world: LostWorld, sent: Sent) -> None:
    """Sa commande n'a pas d'issue, et ne se relit plus : la base se relit tout de suite."""
    service = LostService(world)
    ticket = lost(world, service, sent)
    said = service.passes(2)
    assert len(said[DAMAGED]) == len(said[HELD]) == 1 and sent.closes() == {ticket: 1}


def test_as_long_as_the_base_cannot_tell_the_entries_wait_and_the_exits_leave(world: LostWorld, sent: Sent) -> None:
    world.damage_unread = RecordError("lecture")
    service = LostService(world)
    service.passes(3)
    ticket = world.opens(stop_loss=None)
    for _ in range(ENOUGH):
        service.passes(1)
        assert service.made.loop.view.exits_examined
    assert sent.closes() == {ticket: 1} and world.volumes() == {}
    assert service.intents.asked == 0
    world.damage_unread = None
    service.passes(ENOUGH)
    assert service.intents.asked > 0 and service.state is XmState.OPEN
