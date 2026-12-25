"""Deux courses sous l'arrêt d'urgence, demandées par l'ADR 0052, sur ``FakeBroker``.

- **Un ordre en attente s'exécute pendant son annulation.** L'annulation est refusée sans effet ; la position née de cet
  ordre est vue au passage suivant, puis fermée par son numéro, une seule fois.
- **Le gardien ferme en même temps que nous.** Le second à fermer est refusé sans effet : jamais de position inverse.

Vrais : la boucle simulée, le carnet, la règle de l'arrêt, l'émetteur signé, le répartiteur et le courtier factice. Le
gardien est ``FileGuardian``, le simulateur du dépôt : il ne prouve rien du programme MQL5. Il ne sait fermer que le
symbole ``FX`` : la course se joue donc sur une position ``FX``, et nous seuls fermons celle en or. L'annulation est
demandée par ce banc, pas par le service. Résultat ``SIMULATED`` : ce que fait XM reste l'hypothèse
``H-XM-CLOSE-BY-TICKET``.
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from enum import StrEnum
from pathlib import Path as FsPath
from typing import Any

import pytest

from tests.control_service_support import A
from tests.fake_broker_support import FX, close, quote
from tests.unit.test_exits_under_the_stop_fake_broker import CLOSE_ALL, Bench
from traderia.control.exit_issuance import ExitRequest
from traderia.core.contracts import ManagementCommand
from traderia.core.contracts.enums import CommandStatus, ManagementAction, ManagementReason
from traderia.core.ports import BrokerOrderType, BrokerRequest, BrokerTradeResult, TradeAction

pytestmark = pytest.mark.unit

CANCEL, CLOSE = ManagementAction.CANCEL_PENDING, ManagementAction.CLOSE


class Moment(StrEnum):
    """Quand l'autre agit : la commande est déjà signée dans les deux cas."""

    SIGNED = "signée, pas encore préparée"
    PREPARED = "préparée, juste avant l'appel"


class Race(Bench):
    """Sous l'arrêt, chaque passage annule aussi les ordres en attente, une fois chacun."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: FsPath) -> None:
        super().__init__(monkeypatch, tmp_path)
        self.cancelled: set[int] = set()
        self.meanwhile: dict[tuple[int, Moment], Callable[[], None]] = {}  # par numéro d'ordre ou de position
        self.to_the_broker = self.path.broker.send
        monkeypatch.setattr(self.path.broker, "send", self._call)
        quote(self.path.broker, "1.10000", "1.10010")  # une position ``FX`` ne s'injecte pas sans prix

    def place(self) -> int:
        """Un achat à cours limité, sous le prix, avec son stop."""
        quote(self.path.broker, "1.10000", "1.10010")
        placed = self.to_the_broker(
            BrokerRequest(
                action=TradeAction.PENDING,
                symbol=FX,
                order_type=BrokerOrderType.BUY_LIMIT,
                volume=Decimal("0.01"),
                price=Decimal("1.09900"),
                stop_loss=Decimal("1.09000"),
                magic=self.magic,
            )
        )
        assert placed.order_ticket is not None
        return placed.order_ticket

    def fill(self) -> None:
        quote(self.path.broker, "1.09880", "1.09890")

    def guardian_closes(self) -> None:
        self.path.guardian.set_lock()
        self.path.guardian.tick()

    def decide_exits(self) -> bool:
        decided = super().decide_exits()
        under_the_stop: Any = self.sender._under_the_stop  # posé par le banc
        issuer = under_the_stop()
        if issuer is None:  # aucun arrêt « tout fermer » en vigueur, ou sa copie manque
            return decided
        for order in self.path.broker.open_orders():
            if order.ticket not in self.cancelled:
                self.cancelled.add(order.ticket)
                self._cancel(issuer, order.ticket, order.symbol)
        return decided

    def _cancel(self, issuer: Any, ticket: int, symbol: str) -> None:
        now, broker = self.clock.now(), self.path.broker
        command = issuer.issue(
            ExitRequest(account_ref=A, reason=ManagementReason.KILL_SWITCH, action=CANCEL, order_ticket=ticket),
            positions=broker.positions(),
            orders=broker.open_orders(),
            spec=self._spec(symbol),
            positions_as_of=now,
            now=now,
        )
        self._send(command)

    def _now(self, ticket: int | None, moment: Moment) -> None:
        """L'autre n'agit qu'une fois."""
        if ticket is not None:
            self.meanwhile.pop((ticket, moment), lambda: None)()

    def _send(self, command: ManagementCommand) -> None:
        self._now(command.position_ticket or command.order_ticket, Moment.SIGNED)
        super()._send(command)

    def _call(self, request: BrokerRequest) -> BrokerTradeResult:
        self._now(request.position_ticket or request.order_ticket, Moment.PREPARED)
        return self.to_the_broker(request)

    def only(self, action: ManagementAction, ticket: int) -> CommandStatus | None:
        """L'état de la seule commande de cette sorte pour ce numéro."""
        (command,) = [
            one for one in self.sent if one.action is action and ticket in (one.order_ticket, one.position_ticket)
        ]
        return self.path.journal.status(command.command_id)


@pytest.fixture
def race(monkeypatch: pytest.MonkeyPatch, tmp_path: FsPath) -> Race:
    return Race(monkeypatch, tmp_path)


def test_without_a_race_the_order_is_cancelled_and_opens_nothing(race: Race) -> None:
    order = race.place()
    race.stops.level = CLOSE_ALL
    race.run(5)
    assert race.path.broker.open_orders() == () and race.held() == frozenset()
    assert race.only(CANCEL, order) is CommandStatus.SENT  # acceptée ; une annulation n'exécute rien
    assert [one.position_ticket for one in race.sent if one.action is CLOSE] == [race.ticket]


@pytest.mark.parametrize("moment", Moment)
def test_an_order_filled_during_its_cancellation_becomes_a_position_closed_once(race: Race, moment: Moment) -> None:
    order = race.place()
    race.meanwhile[order, moment] = race.fill
    race.stops.level = CLOSE_ALL
    race.run(1)
    assert race.only(CANCEL, order) is CommandStatus.REJECTED
    assert race.held() == {order}  # née de l'ordre, et pas encore vue ; l'autre est déjà fermée
    race.run(40)
    assert race.held() == frozenset() and race.path.broker.open_orders() == ()
    assert race.only(CLOSE, order) is CommandStatus.FILLED
    assert race.only(CLOSE, race.ticket) is CommandStatus.FILLED
    assert {one.kill_switch_command_id for one in race.sent} == {race.copy.command_id}


@pytest.mark.parametrize(
    ("moment", "written"), [(Moment.SIGNED, CommandStatus.REJECTED), (Moment.PREPARED, CommandStatus.UNKNOWN)]
)
def test_a_position_the_guardian_closes_first_is_never_reversed(
    race: Race, moment: Moment, written: CommandStatus
) -> None:
    """« Position déjà fermée » ne prouve pas que rien n'a été exécuté : l'issue s'écrit inconnue et se relit. Rien ne
    repart pour autant."""
    disputed = race.inject(magic=race.magic, stop_loss="1.09000", symbol=FX)
    held: list[frozenset[int]] = []

    def guardian() -> None:
        race.guardian_closes()
        held.append(race.held())

    race.meanwhile[disputed, moment] = guardian
    race.stops.level = CLOSE_ALL
    race.run(40)
    assert len(held) == 1 and disputed not in held[0]  # fermée par lui, avant notre appel
    assert race.held() == frozenset()
    assert race.only(CLOSE, disputed) is written
    assert race.only(CLOSE, race.ticket) is CommandStatus.FILLED
    assert len(race.sent) == 2  # une fermeture par position de départ, aucune autre commande


def test_a_guardian_that_comes_second_finds_nothing(race: Race) -> None:
    disputed = race.inject(magic=race.magic, stop_loss="1.09000", symbol=FX)
    race.stops.level = CLOSE_ALL
    race.run(5)
    assert race.only(CLOSE, disputed) is CommandStatus.FILLED and race.held() == frozenset()
    before = race.path.broker.send_count
    race.guardian_closes()
    assert race.path.broker.send_count == before  # aucune position lue : aucune demande
    late = race.to_the_broker(close(disputed, BrokerOrderType.SELL, "0.01"))  # il l'avait lue avant notre fermeture
    assert not late.executed
    race.run(5)
    assert race.held() == frozenset() and len(race.sent) == 2
