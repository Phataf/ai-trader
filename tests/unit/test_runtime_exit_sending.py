"""Le pas « sortie due » du service simulé, branche par branche : ``traderia.runtime.exit_sending``.

Le week-end sur ``FakeBroker`` (``test_control_service_weekend_fake_broker.py``) prouve le chemin complet. Ici, chaque
branche où rien ne doit être signé ni envoyé, avec un courtier et un émetteur réduits à ce que le module appelle :

- une lecture du courtier en échec : ``False``, l'émetteur n'est pas appelé ;
- un refus de l'émetteur : ``False``, avec son code, rien n'est envoyé ;
- une signature, un contrat, un carnet ou une base en échec : ``False``, journal critique, rien n'est envoyé ;
- l'état de la commande précédente illisible : ``False``, journal critique, rien n'est signé ;
- une alerte de l'avis : journal critique ; une issue inconnue n'est jamais signée de nouveau ;
- tout autre défaut, et toute erreur de l'envoi, remontent à la boucle.

Dans chaque cas, la sortie reste due : le carnet n'a pas bougé.
"""

from __future__ import annotations

from collections.abc import MutableMapping, Sequence
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError
from structlog.testing import capture_logs

from tests.factories import NOW, management
from tests.unit.test_control_positions_snapshot_read import position
from traderia.control.exit_book import CommandIssued, ExitBookError, ExitOpened, MemoryExitDutyStore
from traderia.control.exit_issuance import ExitRefusal, ExitRefusedError, ExitRequest
from traderia.control.exits import CommandReading, IssuedExit
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.control_service.loop import DueExit
from traderia.core.contracts import ManagementCommand, SymbolSpec
from traderia.core.contracts.enums import CommandStatus, ManagementAction, ManagementReason
from traderia.core.ports import BrokerDisconnectedError, BrokerError, BrokerOrder, BrokerPosition, FixedClock
from traderia.core.signing import SignatureError
from traderia.runtime.exit_sending import BookNoter, SignedExitSender
from traderia.storage.db.command_journal import CommandJournalError, CommandJournalIntegrityError

pytestmark = pytest.mark.unit

A = "xm-demo-a"
HELD = 7
DUE_SINCE = NOW - timedelta(minutes=1)


def a_validation_error() -> ValidationError:
    try:
        SymbolSpec.model_validate({})
    except ValidationError as error:
        return error
    raise AssertionError("un contrat vide devrait être refusé")


class Broker:
    """Port courtier réduit aux deux lectures du module ; avance l'horloge pendant la lecture des positions."""

    def __init__(self, clock: FixedClock, *held: BrokerPosition) -> None:
        self.clock = clock
        self.held = held
        self.positions_error: Exception | None = None
        self.orders_error: Exception | None = None
        self.calls = 0

    def positions(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerPosition, ...]:
        self.calls += 1
        self.clock.advance(1)
        if self.positions_error is not None:
            raise self.positions_error
        return self.held

    def open_orders(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]:
        if self.orders_error is not None:
            raise self.orders_error
        return ()


class Issuer:
    """Émetteur réduit à ``issue`` : garde chaque demande, puis lève ``error`` ou rend une commande."""

    def __init__(self) -> None:
        self.error: Exception | None = None
        self.command = management()
        self.calls: list[tuple[ExitRequest, datetime, datetime]] = []

    def issue(
        self,
        request: ExitRequest,
        *,
        positions: Sequence[BrokerPosition],
        orders: Sequence[BrokerOrder],
        spec: SymbolSpec | None,
        positions_as_of: datetime,
        now: datetime,
    ) -> ManagementCommand:
        self.calls.append((request, positions_as_of, now))
        if self.error is not None:
            raise self.error
        return self.command


class Bench:
    def __init__(self, *, rebuilt: bool = True, last: CommandStatus | None = None) -> None:
        self.clock = FixedClock(NOW)
        self.store = MemoryExitDutyStore()
        self.store.append(
            ExitOpened(account_ref=A, position_ticket=HELD, reason=ManagementReason.HOLDING_RULE, at=DUE_SINCE)
        )
        self.readings: dict[Any, CommandReading] = {}
        if last is not None:
            issued = management()
            self.store.append(
                CommandIssued(
                    account_ref=A,
                    position_ticket=HELD,
                    command_id=issued.command_id,
                    expires_at=NOW + timedelta(seconds=30),
                    at=DUE_SINCE,
                )
            )
            self.readings[issued.command_id] = CommandReading(status=last, at=DUE_SINCE, reason="sans réponse")
        self.recovery = ExitRecovery(self.store, self.clock, accounts=frozenset({A}))
        if rebuilt:
            assert self.recovery.rebuild()
        self.broker = Broker(self.clock, position(HELD))
        self.issuer = Issuer()
        self.sent: list[ManagementCommand] = []
        self.send_error: Exception | None = None
        self.specs: list[str] = []
        self.read_error: Exception | None = None
        self.sender = SignedExitSender(
            account_ref=A,
            recovery=self.recovery,
            broker=self.broker,
            spec=self.spec,
            issuer=self.issuer,
            send=self.send,
            read=self.read,
            clock=self.clock,
        )

    def read(self, command_id: UUID) -> CommandReading | None:
        if self.read_error is not None:
            raise self.read_error
        return self.readings.get(command_id)

    def spec(self, symbol: str) -> SymbolSpec | None:
        self.specs.append(symbol)
        return None

    def send(self, command: ManagementCommand) -> None:
        if self.send_error is not None:
            raise self.send_error
        self.sent.append(command)

    def act(self, ticket: int = HELD) -> bool:
        return self.sender.act(DueExit(position_ticket=ticket, order_ticket=None, due_since=DUE_SINCE))

    def still_due(self) -> bool:
        book = self.recovery.book
        assert book is not None
        return [d.position_ticket for d in book.open_duties(A)] == [HELD]


def events(logs: list[MutableMapping[str, Any]], name: str) -> list[MutableMapping[str, Any]]:
    return [entry for entry in logs if entry["event"] == name]


# --- le chemin qui signe ----------------------------------------------------------------------------------------------


def test_the_close_carries_the_reason_of_the_book_and_the_start_of_the_reading() -> None:
    bench = Bench()
    assert bench.act() is True
    [(request, as_of, now)] = bench.issuer.calls
    assert request == ExitRequest(
        account_ref=A, reason=ManagementReason.HOLDING_RULE, action=ManagementAction.CLOSE, position_ticket=HELD
    )
    assert as_of == NOW  # le début de la lecture, pas sa fin
    assert now == NOW + timedelta(seconds=1)
    assert bench.specs == ["EURUSD"]
    assert bench.sent == [bench.issuer.command]


# --- lecture du courtier ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("read", "error"),
    [
        ("positions", BrokerError("lecture")),
        ("positions", BrokerDisconnectedError("terminal")),
        ("positions", ValueError("ticket")),
        ("orders", BrokerDisconnectedError("terminal")),
    ],
)
def test_a_failed_broker_read_signs_nothing_and_keeps_the_exit_due(read: str, error: Exception) -> None:
    bench = Bench()
    if read == "positions":
        bench.broker.positions_error = error
    else:
        bench.broker.orders_error = error
    with capture_logs() as logs:
        assert bench.act() is False
    assert bench.issuer.calls == [] and bench.sent == []
    [entry] = events(logs, "runtime.exit_target_unread")
    assert entry["log_level"] == "warning" and entry["error_type"] == type(error).__name__
    assert bench.still_due()


# --- refus de l'émetteur ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("code", [ExitRefusal.TARGET_GONE, ExitRefusal.REASON_NOT_ADMITTED])
def test_a_refusal_of_the_signer_sends_nothing_and_names_its_code(code: ExitRefusal) -> None:
    bench = Bench()
    bench.issuer.error = ExitRefusedError(code)
    with capture_logs() as logs:
        assert bench.act() is False
    assert len(bench.issuer.calls) == 1 and bench.sent == []
    [entry] = events(logs, "runtime.exit_not_signed")
    assert entry["log_level"] == "warning" and entry["code"] == code.value and entry["position_ticket"] == HELD
    assert events(logs, "runtime.exit_signing_failed") == []
    assert bench.still_due()


# --- signature, contrat, carnet ou base en échec ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        SignatureError("clé"),
        a_validation_error(),
        ExitBookError("carnet"),
        OperationalError("INSERT", {}, ConnectionError("base")),
        BrokerError("relecture"),
    ],
    ids=["signature", "contract", "book", "database", "reread"],
)
def test_a_signing_contract_book_or_database_error_sends_nothing(error: Exception) -> None:
    bench = Bench()
    bench.issuer.error = error
    with capture_logs() as logs:
        assert bench.act() is False
    assert bench.sent == []
    [entry] = events(logs, "runtime.exit_signing_failed")
    assert entry["log_level"] == "critical" and entry["error_type"] == type(error).__name__
    assert bench.still_due()


def test_any_other_fault_of_the_signer_goes_up_to_the_loop() -> None:
    bench = Bench()
    bench.issuer.error = RuntimeError("défaut")
    with pytest.raises(RuntimeError, match="défaut"):
        bench.act()
    assert bench.sent == []


def test_an_error_of_the_send_goes_up_to_the_loop() -> None:
    bench = Bench()
    bench.send_error = BrokerError("envoi")
    with pytest.raises(BrokerError, match="envoi"):
        bench.act()
    assert len(bench.issuer.calls) == 1


# --- avis du suivi des sorties ----------------------------------------------------------------------------------------


def test_an_unknown_outcome_is_an_alert_and_is_never_signed_again() -> None:
    bench = Bench(last=CommandStatus.UNKNOWN)
    with capture_logs() as logs:
        assert bench.act() is True
    assert bench.issuer.calls == [] and bench.sent == []
    [entry] = events(logs, "runtime.exit_advice_alert")
    assert entry["log_level"] == "critical" and entry["step"] == "RECONCILE" and entry["position_ticket"] == HELD
    assert bench.still_due()


def test_a_command_still_in_the_hands_of_the_gateway_waits_without_an_alert() -> None:
    bench = Bench(last=CommandStatus.PENDING)
    with capture_logs() as logs:
        assert bench.act() is True
    assert bench.issuer.calls == [] and bench.sent == []
    assert events(logs, "runtime.exit_advice_alert") == []


@pytest.mark.parametrize("error", [CommandJournalError("base"), CommandJournalIntegrityError("suite abîmée")])
def test_an_unreadable_previous_command_signs_nothing_then_the_exit_is_followed_again(error: Exception) -> None:
    """« Non lu » n'est ni « aucune commande », qui signerait deux fois, ni un défaut, qui arrêterait la boucle."""
    bench = Bench(last=CommandStatus.REJECTED)
    bench.read_error = error
    with capture_logs() as logs:
        assert bench.act() is False
    assert bench.issuer.calls == [] and bench.sent == []
    [entry] = events(logs, "runtime.exit_command_unread")
    assert entry["log_level"] == "critical" and entry["error_type"] == type(error).__name__
    assert entry["position_ticket"] == HELD
    assert bench.still_due()

    bench.read_error = None
    assert bench.act() is True
    assert bench.sent == [bench.issuer.command]


# --- rien à lire ------------------------------------------------------------------------------------------------------


def test_without_a_book_read_back_nothing_is_read_nor_signed() -> None:
    bench = Bench(rebuilt=False)
    assert bench.act() is False
    assert bench.broker.calls == 0 and bench.issuer.calls == []


def test_an_exit_no_longer_open_is_left_alone() -> None:
    bench = Bench()
    assert bench.act(ticket=HELD + 1) is True
    assert bench.broker.calls == 0 and bench.issuer.calls == []


def test_a_pending_order_to_cancel_is_not_this_step() -> None:
    bench = Bench()
    assert bench.sender.act(DueExit(position_ticket=None, order_ticket=9, due_since=DUE_SINCE)) is False
    assert bench.broker.calls == 0 and bench.issuer.calls == []


# --- le carnet donné à l'émetteur -------------------------------------------------------------------------------------


def test_the_noter_refuses_without_a_book_and_writes_through_the_live_book() -> None:
    issued = IssuedExit(command_id=management().command_id, expires_at=NOW + timedelta(seconds=30))
    with pytest.raises(ExitBookError):
        BookNoter(Bench(rebuilt=False).recovery).issued(A, HELD, issued, now=NOW)
    bench = Bench()
    BookNoter(bench.recovery).issued(A, HELD, issued, now=NOW)
    book = bench.recovery.book
    assert book is not None
    [duty] = book.open_duties(A)
    assert duty.commands == (issued,)
