"""Position sans stop et arrêt d'urgence, sur ``FakeBroker`` : le chemin entier, de la règle au courtier.

Vrais : la boucle simulée, le carnet, les deux règles, l'émetteur signé, le répartiteur et le courtier factice.
Fictifs : la base de l'émetteur, le journal des commandes et la copie de l'arrêt. Résultat ``SIMULATED``, qui ne mesure
rien. Que XM ferme par numéro reste l'hypothèse ``H-XM-CLOSE-BY-TICKET``.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from pathlib import Path as FsPath
from typing import Any
from uuid import UUID

import pytest
from structlog.testing import capture_logs

from tests.control_service_support import A
from tests.fake_broker_support import FX, GOLD, quote
from tests.unit.test_control_commands import BINDING as SIGNING
from tests.unit.test_control_commands import RING, SETTINGS
from tests.unit.test_control_exit_issuance import AT, held, request, resting, spec
from tests.unit.test_control_service_emergency_exits import Stops, stop
from tests.unit.test_control_service_weekend_fake_broker import BINDING, CUTOFF, PASS, Weekend
from traderia.control.exit_issuance import ExitRefusal, ExitRefusedError, assemble_exit_command
from traderia.control.position_identity import numbers_of
from traderia.control.unprotected import EntryRecord, StopReading
from traderia.control_service.emergency_exits import EmergencyExits
from traderia.control_service.loop import QuoteReading
from traderia.control_service.stop_exits import StopExits
from traderia.core.contracts import KillSwitchCommand, ManagementCommand
from traderia.core.contracts.enums import CommandStatus, KillSwitchLevel, ManagementAction, ManagementReason, Side
from traderia.core.ids import uuid7
from traderia.mt5.fake_broker import LoseResponse, Timeout

pytestmark = pytest.mark.unit

R, Act = ManagementReason, ManagementAction
CLOSE_ALL = KillSwitchLevel.CLOSE_ALL_AND_LOCK


# --- la signature -----------------------------------------------------------------------------------------------------


def signed(reason: ManagementReason, action: ManagementAction, stop_id: UUID | None) -> ManagementCommand:
    return assemble_exit_command(
        request(reason, action),
        positions=(held(),),
        orders=(resting(),),
        spec=spec(),
        binding=SIGNING,
        keyring=RING,
        now=AT,
        settings=SETTINGS,
        stop_id=stop_id,
    )


@pytest.mark.parametrize("action", [Act.CLOSE, Act.CANCEL_PENDING])
def test_with_the_copied_stop_a_whole_close_or_a_cancel_is_signed(action: ManagementAction) -> None:
    stop_id = uuid7()
    command = signed(R.KILL_SWITCH, action, stop_id)
    RING.verify(command)
    assert (command.reason, command.action, command.kill_switch_command_id) == (R.KILL_SWITCH, action, stop_id)


@pytest.mark.parametrize(
    ("action", "copied", "code"),
    [
        (Act.CLOSE, False, ExitRefusal.REASON_NOT_ADMITTED),
        (Act.PARTIAL_CLOSE, True, ExitRefusal.ACTION_NOT_ADMITTED),
        (Act.MOVE_STOP, True, ExitRefusal.ACTION_NOT_ADMITTED),
    ],
    ids=["sans-copie", "partielle", "deplacement-de-stop"],
)
def test_the_stop_opens_nothing_else(action: ManagementAction, copied: bool, code: ExitRefusal) -> None:
    with pytest.raises(ExitRefusedError) as refused:
        signed(R.KILL_SWITCH, action, uuid7() if copied else None)
    assert refused.value.code is code


def test_another_reason_never_cites_the_stop() -> None:
    assert signed(R.HOLDING_RULE, Act.CLOSE, uuid7()).kill_switch_command_id is None


# --- le chemin entier -------------------------------------------------------------------------------------------------


class Bench(Weekend):
    """Le compte du week-end, un lundi, avec les deux règles en plus de celles du mandat."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: FsPath) -> None:
        super().__init__(monkeypatch, tmp_path)
        self.stops, self.copy, self.copied = Stops(), stop(), True
        self.emergency = EmergencyExits(
            self.recovery,
            account_ref=A,
            stops=self.stops,
            copied=self.read_copy,
            close_by_ticket_proven=True,  # vrai de FakeBroker ; H-XM-CLOSE-BY-TICKET pour XM
            monotonic=lambda: self.clock.now().timestamp(),
        )
        self.missing = StopExits(
            self.recovery, account_ref=A, magic=BINDING.magic, monotonic=lambda: self.clock.now().timestamp()
        )
        self.entries: list[EntryRecord] = []
        issuer: Any = self.sender._issuer

        def citing() -> Any:
            stop_id = self.emergency.citable()
            return None if stop_id is None else issuer.citing(stop_id)

        self.sender._under_the_stop = citing

    def read_copy(self, account_ref: str) -> KillSwitchCommand | None:
        return self.copy if self.copied else None

    def push_quotes(self) -> QuoteReading:
        quote(self.path.broker, "1.10000", "1.10010")
        return super().push_quotes()

    def decide_exits(self) -> bool:
        reading = StopReading.take(
            lambda: self.entries, self.path.broker.positions, lambda: self.clock.now().timestamp()
        )
        done = [
            self.emergency.decide([numbers_of(one) for one in reading.positions], hedging=True),
            self.missing.decide(reading),
            super().decide_exits(),
        ]
        return all(done)

    def inject(self, *, magic: int, stop_loss: str | None = None, symbol: str = GOLD) -> int:
        level = None if stop_loss is None else Decimal(stop_loss)
        return self.path.broker.inject_position(symbol, Side.BUY, Decimal("0.01"), stop_loss=level, magic=magic)

    def known(self, ticket: int) -> EntryRecord:
        """L'entrée qui a ouvert cette position, avec son numéro."""
        held = next(one for one in self.path.broker.positions() if one.ticket == ticket)
        return EntryRecord(
            symbol=held.symbol, side=held.side, status=CommandStatus.FILLED, numbers=frozenset({held.identifier})
        )

    def reasons(self) -> dict[int | None, ManagementReason]:
        return {command.position_ticket: command.reason for command in self.sent}


@pytest.fixture
def bench(monkeypatch: pytest.MonkeyPatch, tmp_path: FsPath) -> Bench:
    return Bench(monkeypatch, tmp_path)


@pytest.mark.parametrize(
    ("symbol", "stop_loss"), [(GOLD, "1990.00"), (FX, "1.09000")], ids=["meme-symbole", "autre-symbole"]
)
def test_the_stop_closes_every_position_once_and_cites_its_copy(bench: Bench, symbol: str, stop_loss: str) -> None:
    bench.run(3)
    by_hand = bench.inject(magic=0, stop_loss=stop_loss, symbol=symbol)
    assert bench.sent == []
    bench.stops.level = CLOSE_ALL
    bench.run(40)
    assert bench.held() == frozenset()
    assert bench.reasons() == {bench.ticket: R.KILL_SWITCH, by_hand: R.KILL_SWITCH}
    assert len(bench.sent) == 2 and {one.kill_switch_command_id for one in bench.sent} == {bench.copy.command_id}


def test_nothing_leaves_before_the_copy_of_the_stop(bench: Bench) -> None:
    bench.stops.level, bench.copied = CLOSE_ALL, False
    with capture_logs() as logs:
        bench.run(10)
    assert bench.sent == [] and bench.held() == {bench.ticket}
    assert [one for one in logs if one["event"] == "runtime.exit_waits_for_the_stop"]
    bench.copied = True
    bench.run(40)
    assert bench.held() == frozenset() and len(bench.sent) == 1


def test_a_close_due_for_another_reason_never_waits_for_that_copy(bench: Bench) -> None:
    """Vendredi soir : la règle du mandat ferme la nôtre ; celle du propriétaire attend la copie."""
    by_hand = bench.inject(magic=0, stop_loss="1990.00")
    bench.stops.level, bench.copied = CLOSE_ALL, False
    bench.to(CUTOFF - timedelta(seconds=PASS))
    bench.run(40)
    assert bench.reasons() == {bench.ticket: R.HOLDING_RULE}
    assert bench.held() == {by_hand}


def test_a_position_kept_when_the_owner_lifts_the_stop_is_not_closed(bench: Bench) -> None:
    """Arrêt posé, copie en retard : rien n'est parti. Le propriétaire le lève pour garder ses positions."""
    by_hand = bench.inject(magic=0, stop_loss="1990.00")
    bench.stops.level, bench.copied = CLOSE_ALL, False
    bench.run(5)
    bench.stops.level, bench.copied = KillSwitchLevel.NONE, True
    bench.run(40)
    assert bench.sent == [] and bench.held() == {bench.ticket, by_hand}


@pytest.mark.parametrize("lost", [Timeout(executed=False), LoseResponse()], ids=["non-executee", "executee"])
def test_a_lost_answer_under_the_stop_never_gives_a_second_close(bench: Bench, lost: Timeout | LoseResponse) -> None:
    bench.stops.level = CLOSE_ALL
    bench.path.broker.script_send(lost)
    bench.run(40)
    (close,) = bench.sent
    assert bench.path.journal.status(close.command_id) is CommandStatus.UNKNOWN
    assert bench.path.broker.send_count == 2  # l'entrée, puis cette fermeture


def test_our_position_without_a_stop_is_closed_even_if_its_number_was_lost(bench: Bench) -> None:
    bare = bench.inject(magic=BINDING.magic)
    bench.entries = [
        EntryRecord(symbol=GOLD, side=Side.BUY, status=CommandStatus.FILLED),
        bench.known(bench.ticket),
    ]
    bench.run(12)
    assert bench.reasons() == {bare: R.MISSING_STOP} and len(bench.sent) == 1
    assert bench.held() == {bench.ticket}  # l'autre a son stop


def test_a_position_no_entry_explains_stays_open_and_said(bench: Bench) -> None:
    bare = bench.inject(magic=BINDING.magic)
    bench.entries = [bench.known(bench.ticket)]
    with capture_logs() as logs:
        bench.run(12)
    assert bench.sent == [] and bench.held() == {bench.ticket, bare}
    assert [one["position_tickets"] for one in logs if one["event"] == "stop_exits.unexplained"] == [[bare]]
