"""Un ordre en attente s'exécute pendant que le programme l'annule (ADR 0052, condition 1 ; ADR 0058, § 8).

Le courtier refuse l'annulation, et une position existe, avec son stop. Prouvé ici, par la boucle entière :

- la position est nommée au passage suivant, par une ligne critique ;
- le compte n'est jamais dit vide, ni l'arrêt fini, tant que les ordres, les transactions et les positions n'ont pas
  tous été relus, même quand le terminal ne montre encore ni la position ni sa marge, même après la mort du programme ;
- sous l'arrêt d'urgence, l'annulation n'attend pas la preuve qu'une fermeture par numéro n'ouvre rien ; la position,
  elle, attend cette preuve.

Le banc est celui de ``test_xm_recovery_fake_broker`` : vraie boucle, vraies étapes, vraie signature, courtier factice,
base en mémoire. S'y ajoute la vraie annulation. L'ordre s'exécute parce que le prix descend jusqu'à lui, juste avant
que son annulation n'arrive au serveur. Résultat ``SIMULATED``, qui ne mesure rien et ne prouve rien sur XM.
"""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import replace
from decimal import Decimal
from pathlib import Path as FsPath
from typing import Any
from uuid import UUID

import pytest
from structlog.testing import capture_logs

from tests.control_path_support import MAGIC
from tests.control_service_support import A
from tests.fake_broker_support import GOLD
from tests.unit.test_control_service_emergency_exits import CLOSE_ALL, Stops, stop
from tests.unit.test_xm_recovery_fake_broker import SILENCE, Fault, Moment, Program, World
from traderia.control import exit_issuance
from traderia.control.exit_issuance import CitingIssuer, ExitIssuer
from traderia.control.proof_schedule import ProofSchedule
from traderia.control.unprotected import EntryRecord
from traderia.control_service.emergency_exits import EmergencyCancels, EmergencyExits
from traderia.control_service.exit_alerts import WaitCause
from traderia.control_service.resting_orders import RestingOrders
from traderia.control_service.xm_loop import EndKind, LoopView
from traderia.core.contracts import ManagementCommand
from traderia.core.contracts.enums import CommandStatus, ManagementAction, ManagementReason, Side
from traderia.core.ids import order_comment, uuid7
from traderia.core.ports import (
    BrokerAccountInfo,
    BrokerOrderType,
    BrokerPosition,
    BrokerRequest,
    BrokerTradeResult,
    TradeAction,
    TradeRetcode,
)
from traderia.mt5.settlement import Settlement
from traderia.runtime.exit_sending import SignedExitSender
from traderia.runtime.xm_cancels import XmCancels

pytestmark = pytest.mark.unit

R, S = ManagementReason, CommandStatus
REACHED = Decimal("1899.00")  # le prix descend jusqu'à l'ordre
STOPPED = Decimal("1889.00")  # puis jusqu'au stop de sa position


class Race(World):
    def __init__(self, tmp_path: FsPath) -> None:
        super().__init__(tmp_path)
        self.stops, self.copy = Stops(), stop()
        self.racing = False  # l'ordre s'exécute juste avant son annulation
        self.hidden = False  # le terminal est en retard : ni la position, ni sa marge
        self.margin_shown = False  # la marge, elle, est à jour
        self._shown, self._account = self.broker.positions, self.broker.account_info

    def positions(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerPosition, ...]:
        return () if self.hidden else self._shown(symbol=symbol, magic=magic, comment=comment)

    def account_info(self) -> BrokerAccountInfo:
        info = self._account()
        if not self.hidden or self.margin_shown:
            return info
        return replace(info, margin=Decimal(0), free_margin=info.equity, margin_level_pct=None)

    def really_held(self) -> frozenset[int]:
        return frozenset(one.ticket for one in self._shown())

    def rest(self) -> int:
        """Un ordre du programme, loin sous le prix, avec son stop."""
        placed = self.broker.send(
            BrokerRequest(
                action=TradeAction.PENDING,
                symbol=GOLD,
                order_type=BrokerOrderType.BUY_LIMIT,
                volume=Decimal("0.01"),
                price=Decimal("1900.00"),
                stop_loss=Decimal("1890.00"),
                take_profit=None,
                magic=MAGIC,
                comment=order_comment(uuid7()),
            )
        )
        assert placed.known_retcode is TradeRetcode.PLACED and placed.order_ticket is not None
        self.entries.append(
            EntryRecord(symbol=GOLD, side=Side.BUY, status=S.SENT, numbers=frozenset({placed.order_ticket}))
        )
        return placed.order_ticket

    def falls_to(self, bid: Decimal) -> None:
        self.broker.push_tick(GOLD, bid, bid + Decimal("0.20"))

    def transmit(self, request: BrokerRequest) -> BrokerTradeResult:
        if request.action is TradeAction.REMOVE and self.racing:
            self.racing = False
            self.falls_to(REACHED)
        return super().transmit(request)

    def cancellations(self) -> tuple[ManagementCommand, ...]:
        self.ask()
        return tuple(
            one
            for one in self.commands.values()
            if isinstance(one, ManagementCommand) and one.action is ManagementAction.CANCEL_PENDING
        )

    def answers(self) -> list[tuple[ManagementReason, CommandStatus]]:
        return [(one.reason, self.moves[one.command_id].status) for one in self.cancellations()]


class Service(Program):
    """Un lancement du service, avec la vraie annulation. ``proven`` : une fermeture par numéro n'ouvre rien."""

    def __init__(self, world: Race, *, proven: bool = False) -> None:
        super().__init__(world)
        parts = self.exits._parts
        sender = parts.sender
        assert isinstance(sender, SignedExitSender) and isinstance(sender._issuer, ExitIssuer)
        issuer = sender._issuer
        closes = EmergencyExits(
            parts.recovery,
            account_ref=A,
            stops=world.stops,
            copied=lambda _ref: world.copy,
            close_by_ticket_proven=proven,
            monotonic=self.monotonic,
        )
        cancels = EmergencyCancels(
            account_ref=A, stops=world.stops, copied=lambda _ref: world.copy, hedging=lambda: True
        )

        def citing(stop_id: UUID | None) -> CitingIssuer | None:
            return None if stop_id is None else issuer.citing(stop_id)

        def send(command: ManagementCommand) -> CommandStatus | WaitCause | None:
            answer = sender._send(command)
            assert answer is None or isinstance(answer, (CommandStatus, WaitCause))
            return answer

        sender._under_the_stop = lambda: citing(closes.citable())
        self.exits._parts = replace(
            parts,
            emergency=closes,
            cancels=XmCancels(
                RestingOrders(
                    account_ref=A,
                    magic=MAGIC,
                    emergency=cancels.acting,
                    signed=world.cancellations,
                    clock=world.clock,
                    monotonic=self.monotonic,
                ),
                account_ref=A,
                broker=world.broker,
                positions=self.exits.positions,
                signed=world.cancellations,
                read=sender._read,
                issuer=issuer,
                under_the_stop=lambda: citing(cancels.citable()),
                send=send,
                apply=self.settle,
                clock=world.clock,
                schedule=ProofSchedule(self.monotonic),
                opening=parts.opening,
                room=lambda: True,
                lease_ready=lambda: True,
                brief=nullcontext,
                failures=parts.failures,
                monotonic=self.monotonic,
            ),
        )

    def settle(self, command: ManagementCommand, found: Settlement) -> CommandStatus:
        """``Dispatcher.apply``, sans le répartiteur, que le banc ne donne pas."""
        if found.status is not S.UNKNOWN:
            self.gateway.move(command.command_id, S.UNKNOWN, found.status, found.reason)
        return found.status

    def passes(self, count: int) -> list[LoopView]:
        """Ce que la boucle montre à chaque passage, jusqu'à sa fin."""
        views: list[LoopView] = []
        for _ in range(count):
            assert self.run(1)
            views.append(self.loop.view)
            if views[-1].ended is not None:
                break
        return views


@pytest.fixture
def race(monkeypatch: pytest.MonkeyPatch, tmp_path: FsPath) -> Race:
    built = Race(tmp_path)
    monkeypatch.setattr(built.broker, "positions", built.positions)
    monkeypatch.setattr(built.broker, "account_info", built.account_info)
    monkeypatch.setattr(exit_issuance, "ContractStore", lambda engine: built.signed)
    return built


def filled(logs: list[Any]) -> list[Any]:
    return [log for log in logs if log["event"] == "xm_cancels.order_filled"]


def resting(views: list[LoopView]) -> set[tuple[int, ...]]:
    return {one.left.resting_orders for one in views if one.left is not None}


# --- sous l'arrêt d'urgence -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("proven", [False, True], ids=["preuve-absente", "preuve-faite"])
def test_the_position_is_named_at_the_next_pass_and_closed_only_once_the_proof_exists(race: Race, proven: bool) -> None:
    ticket = race.rest()
    race.stops.level, race.racing = CLOSE_ALL, True
    program = Service(race, proven=proven)
    with capture_logs() as logs:
        assert program.run(1)
        assert race.answers() == [(R.KILL_SWITCH, S.REJECTED)]  # partie sans attendre la preuve, refusée
        assert race.really_held() == {ticket} and filled(logs) == []
        assert program.run(1)
        [line] = filled(logs)
        assert program.run(20)
    assert (line["log_level"], line["order_ticket"], line["position_identifiers"]) == ("critical", ticket, [ticket])
    assert filled(logs) == [line] and len(race.cancellations()) == 1
    assert race.closes() == ({None: 1, ticket: 1} if proven else {None: 1})
    assert race.really_held() == (frozenset() if proven else {ticket})


# --- arrêt demandé ----------------------------------------------------------------------------------------------------


def test_an_order_cancelled_in_time_lets_the_stop_end_on_an_empty_account(race: Race) -> None:
    race.rest()
    program = Service(race)
    program.loop.request_stop()
    with capture_logs() as logs:
        views = program.passes(20)
    assert views[-1].ended is not None and views[-1].ended.kind is EndKind.FLAT
    assert race.answers() == [(R.PENDING_EXPIRY, S.SENT)] and filled(logs) == []


def test_the_stop_ends_only_once_the_owner_names_the_position(race: Race) -> None:
    ticket = race.rest()
    race.racing = True
    program = Service(race)
    program.loop.request_stop()
    with capture_logs() as logs:
        views = program.passes(20)
    assert len(views) == 20 and race.answers() == [(R.PENDING_EXPIRY, S.REJECTED)]
    assert len(filled(logs)) == 1 and race.really_held() == {ticket}
    program.loop.allow_left_open(frozenset({ticket}))
    [last] = program.passes(1)
    assert last.ended is not None and last.ended.kind is EndKind.POSITIONS_LEFT
    assert race.closes() == {None: 1}


def test_a_position_not_shown_yet_never_lets_the_account_be_called_empty(race: Race) -> None:
    ticket = race.rest()
    race.racing = race.hidden = True
    program = Service(race)
    program.loop.request_stop()
    with capture_logs() as logs:
        views = program.passes(60)
        assert len(views) == 60 and resting(views) == {(ticket,)}
        assert program.exits.proven_flat  # les positions et la marge seules diraient le compte vide
        assert not program.exits._parts.outage.account_empty
        assert filled(logs) == [] and race.offered == []
        race.hidden = False
        assert len(program.passes(40)) == 40
    assert len(filled(logs)) == 1 and race.really_held() == {ticket}


def test_a_margin_already_shown_is_enough_to_refuse_the_empty_list(race: Race) -> None:
    race.rest()
    race.racing = race.hidden = race.margin_shown = True
    program = Service(race)
    program.loop.request_stop()
    with capture_logs() as logs:
        assert len(program.passes(60)) == 60
    assert not program.exits.proven_flat and race.offered == []
    assert "xm_reading.list_not_proven" in {log["event"] for log in logs}


def test_a_position_opened_then_closed_by_its_stop_is_named_before_the_end(race: Race) -> None:
    ticket = race.rest()
    race.racing = race.hidden = True
    program = Service(race)
    program.loop.request_stop()
    with capture_logs() as logs:
        assert len(program.passes(3)) == 3 and race.really_held() == {ticket}
        race.falls_to(STOPPED)
        assert race.really_held() == frozenset()
        views = program.passes(40)
    [line] = filled(logs)
    assert (line["end"], line["log_level"]) == ("POSITION_CLOSED", "critical")
    assert views[-1].ended is not None and views[-1].ended.kind is EndKind.FLAT


# --- le programme meurt -----------------------------------------------------------------------------------------------


def test_the_program_dies_before_the_refusal_is_written_and_the_next_one_finds_the_position(race: Race) -> None:
    """Personne ne redemande l'arrêt : l'annulation signée suffit à chercher ce que l'ordre est devenu."""
    ticket = race.rest()
    race.racing, race.faults = True, {Moment.EXECUTED: Fault.KILLED}
    first = Service(race)
    first.loop.request_stop()
    assert not first.run(1)
    race.clock.advance(SILENCE.total_seconds())
    race.hidden = True
    second = Service(race)
    with capture_logs() as logs:
        assert second.run(5)
        assert race.offered == [] and filled(logs) == []  # rien n'est dit du compte tant que la position manque
        race.hidden = False
        assert second.run(40)
    [line] = filled(logs)
    assert (line["log_level"], line["position_identifiers"]) == ("critical", [ticket])
    assert race.answers() == [(R.PENDING_EXPIRY, S.FAILED)] and race.closes() == {None: 1}
    assert race.really_held() == {ticket}
