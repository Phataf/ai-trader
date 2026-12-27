"""Une fermeture XM ne part de nouveau que si l'échec de la précédente est certain ; jamais sur une issue inconnue.

Vrais : les sorties XM, l'expéditeur signé, l'envoi XM, le répartiteur et le carnet des sorties. Fictifs : l'émetteur,
le journal des commandes et le courtier. L'émetteur d'ici signe tout ce qu'on lui demande : la règle tient donc sans
le second contrôle, que le vrai émetteur refait dans sa transaction (``test_control_exit_issuance.py``). Seul le
dernier essai prend le vrai émetteur, sur une base en mémoire : la règle qu'il montre est la sienne.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest
from sqlalchemy import Engine
from structlog.testing import capture_logs

from tests.control_path_support import Journal
from tests.factories import management
from tests.modification_support import no_previous_modification
from tests.unit.test_control_commands import BINDING, RING, SETTINGS
from tests.unit.test_control_exit_issuance import MemoryEngine, MemoryStore
from tests.unit.test_mt5_reconcile import MAGIC, VOLUME
from tests.unit.test_runtime_xm_exits import A, Bench
from traderia.control import exit_issuance
from traderia.control.exit_issuance import ExitIssuer, ExitRequest
from traderia.control.exits import IssuedExit
from traderia.control_service.exit_alerts import WaitCause
from traderia.control_service.loop import DueExit
from traderia.control_service.xm_loop import ExitAct
from traderia.core.contracts import ManagementCommand, SymbolSpec
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import (
    BrokerDisconnectedError,
    BrokerOrder,
    BrokerOutcomeUnknownError,
    BrokerPosition,
    BrokerTradeResult,
    TradeRetcode,
)
from traderia.mt5.dispatch import Call, Command, Dispatcher, TransitionError
from traderia.mt5.prepare import PreparationRefusedError
from traderia.mt5.reconcile import ReconcileStatus
from traderia.runtime.exit_sending import BookNoter, ExitIssuing, SignedExitSender
from traderia.runtime.xm_exits import ExitDoubt
from traderia.runtime.xm_failures import XmFailures
from traderia.runtime.xm_sending import BrokerAnswers, XmSend
from traderia.storage.audit import AuditLog
from traderia.storage.db.command_journal import CommandJournalError

pytestmark = pytest.mark.unit

S = CommandStatus
REFUSED = BrokerTradeResult(retcode=int(TradeRetcode.REJECT))
DONE = BrokerTradeResult(retcode=int(TradeRetcode.DONE), volume=VOLUME, price=Decimal("4530.00"))
CERTAIN = {S.REJECTED, S.EXPIRED, S.CANCELLED, S.FAILED}
HOURS = (2, 30, 60, 600, 3_600, 86_400)  # secondes entre deux passages, de plus en plus


class Commands(Journal):
    """Le journal des commandes. ``mute`` : la base ne rend pas l'état. ``deaf`` : elle n'écrit pas la réponse."""

    mute = deaf = False

    def status(self, command_id: UUID) -> CommandStatus | None:
        if self.mute:
            raise CommandJournalError("base")
        return super().status(command_id)

    def move(self, command_id: UUID, before: CommandStatus, after: CommandStatus, reason: str) -> None:
        if self.deaf and before is S.SENDING:
            raise CommandJournalError("base")
        super().move(command_id, before, after, reason)


class Terminal:
    def __init__(self, bench: Bench) -> None:
        self._bench = bench

    def positions(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerPosition, ...]:
        return self._bench.held

    def open_orders(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]:
        return self._bench.orders


class Chain(Bench):
    """De la sortie due jusqu'au courtier. ``says`` : ce qu'il répond à une demande reçue."""

    def __init__(self, says: BrokerTradeResult | Exception = DONE) -> None:
        super().__init__()
        self.says = says
        self.commands = Commands(self.clock)
        self.signed_closes: list[ManagementCommand] = []
        self.received: list[float] = []  # l'instant de chaque demande reçue par le courtier
        self.issuer: ExitIssuing | None = None  # le vrai, pour le dernier essai
        self.on_prepare: Callable[[], None] = lambda: None
        self.refusals: tuple[str, ...] = ()
        answers = BrokerAnswers(self.prepare)
        self.dispatcher = Dispatcher(
            journal=self.commands,
            verify=lambda _command: self.refusals,
            prepare=answers.prepare,
            entry_doubts=lambda _ref: (),
            stop_move_unknown=lambda _ticket: False,
            stop_state=lambda _ref: None,
            clock=self.clock,
            modifications=no_previous_modification(),
        )
        send = XmSend(
            self.dispatcher.dispatch,
            account_ref=A,
            held_here=answers.held_here,
            sending=self.exits.sending,
            failures=XmFailures(account_ref=A, lease_taken=lambda: False),
        )
        self.sender = SignedExitSender(
            account_ref=A,
            recovery=self.recovery,
            broker=Terminal(self),
            spec=lambda _symbol: None,
            issuer=self,
            send=send.close,
            read=self.commands.moves.get,
            clock=self.clock,
            alerts=self.alerts,
        )

    def attempt(self, due: DueExit) -> tuple[bool, WaitCause | None]:
        return self.sender.attempt(due)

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
        assert request.position_ticket is not None
        if self.issuer is not None:
            signed = self.issuer.issue(
                request, positions=positions, orders=orders, spec=spec, positions_as_of=positions_as_of, now=now
            )
            self.signed_closes.append(signed)
            return signed
        command = management(
            action=request.action,
            new_stop_loss=None,
            position_ticket=request.position_ticket,
            position_volume_lots=VOLUME,
            created_at=now,
            expires_at=now + timedelta(seconds=30),
        )
        self.commands.add(command)
        self.signed_closes.append(command)
        issued = IssuedExit(command_id=command.command_id, expires_at=command.expires_at)
        BookNoter(self.recovery).issued(A, request.position_ticket, issued, now=now)
        return command

    def prepare(self, _command: Command) -> Call:
        self.on_prepare()
        return self.call

    def call(self) -> BrokerTradeResult:
        if isinstance(self.says, BrokerDisconnectedError):  # constaté avant tout appel : il n'a rien reçu
            raise self.says
        self.received.append(self.now)
        if isinstance(self.says, Exception):
            raise self.says
        return self.says

    def step(self, seconds: float = 0) -> ExitAct:
        """Un passage, ``seconds`` après le précédent, en plus des deux secondes du banc."""
        self.later(seconds)
        assert self.look()
        [due] = self.due()
        act = self.exits.act(due)
        self.exits.watch(decided=True)
        return act

    def statuses(self) -> list[CommandStatus]:
        return [self.commands.moves[one.command_id].status for one in self.signed_closes]


# --- issue inconnue : jamais une seconde demande ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("says", "status"),
    [
        pytest.param(BrokerOutcomeUnknownError("réponse perdue"), S.UNKNOWN, id="reponse-perdue"),
        pytest.param(OSError("défaut imprévu"), S.UNKNOWN, id="defaut-imprevu"),
        pytest.param(BrokerTradeResult(retcode=int(TradeRetcode.TIMEOUT)), S.UNKNOWN, id="delai-du-serveur"),
        pytest.param(BrokerTradeResult(retcode=int(TradeRetcode.DONE)), S.UNKNOWN, id="reponse-incomplete"),
        pytest.param(BrokerTradeResult(retcode=int(TradeRetcode.PLACED)), S.SENT, id="acceptee-sans-execution"),
    ],
)
def test_an_unknown_outcome_is_never_sent_again(says: BrokerTradeResult | Exception, status: CommandStatus) -> None:
    chain = Chain(says)
    chain.owe()
    chain.step()
    assert chain.statuses() == [status]
    chain.says = DONE  # le courtier répondrait bien maintenant : ce n'est pas une raison de renvoyer
    with capture_logs() as logs:
        for seconds in HOURS:
            assert chain.step(seconds) is ExitAct.BLOCKED
    assert len(chain.received) == len(chain.signed_closes) == 1 and chain.statuses() == [status]
    assert set(chain.alerts.why_waiting.values()) == {WaitCause.PREVIOUS_UNSETTLED}
    assert ExitDoubt.EXIT_DUE in chain.exits.doubts()  # aucune entrée ne s'ouvre pendant ce temps
    overdue = [log for log in logs if log["event"] == "exit_alert.overdue"]
    assert overdue and {log["log_level"] for log in overdue} == {"critical"}


def test_an_answer_the_base_did_not_write_is_never_sent_again() -> None:
    """Le courtier a refusé, mais la base garde « j'envoie » : personne ne peut plus le prouver ici."""
    chain = Chain(REFUSED)
    chain.owe()
    chain.commands.deaf = True
    chain.step()
    chain.commands.deaf, chain.says = False, DONE
    for seconds in HOURS:
        assert chain.step(seconds) is ExitAct.BLOCKED
    assert len(chain.received) == 1 and chain.statuses() == [S.SENDING]


def test_only_the_proof_that_nothing_was_done_allows_one_new_try() -> None:
    """Le seul chemin qui sort d'une issue inconnue vers un nouvel essai : la relecture du courtier prouve que rien n'a
    été exécuté, et ``FAILED`` s'écrit. Ne rien trouver n'est pas cette preuve. La seconde réponse se perd aussi :
    l'attente recommence, sans troisième demande."""
    chain = Chain(BrokerOutcomeUnknownError("réponse perdue"))
    chain.owe()
    chain.step()
    [first] = chain.signed_closes
    for found in (ReconcileStatus.NO_TRACE, ReconcileStatus.NOT_EXECUTED):
        for seconds in HOURS[:4]:
            assert chain.step(seconds) is ExitAct.BLOCKED
        assert len(chain.received) == 1 and chain.statuses() == [S.UNKNOWN]
        chain.dispatcher.settle(first, found)
    assert chain.statuses() == [S.FAILED]
    assert chain.step() is ExitAct.TRIED
    for seconds in HOURS[:4]:
        assert chain.step(seconds) is ExitAct.BLOCKED
    assert len(chain.received) == len(chain.signed_closes) == 2 and chain.statuses() == [S.FAILED, S.UNKNOWN]


# --- échec certain : un nouvel essai, de plus en plus espacé ----------------------------------------------------------


def test_a_certain_refusal_is_tried_again_after_one_to_sixty_seconds() -> None:
    chain = Chain(REFUSED)
    chain.owe()
    for _ in range(200):  # un passage toutes les deux secondes
        chain.step()
    gaps = [after - before for before, after in zip(chain.received, chain.received[1:], strict=False)]
    assert gaps[:6] == [2, 2, 4, 8, 16, 32] and set(gaps[6:]) == {60}
    assert set(chain.statuses()) == {S.REJECTED}


@pytest.mark.parametrize("case", ["prix", "signature", "liaison", "echeance"])
def test_a_close_that_never_left_has_a_certain_status_before_the_next(case: str) -> None:
    chain = Chain()
    chain.owe()

    def no_price() -> None:
        raise PreparationRefusedError("PRICE_MISSING", "aucun prix")

    if case == "prix":
        chain.on_prepare = no_price
    elif case == "signature":
        chain.refusals = ("signature refusée",)
    elif case == "liaison":
        chain.says = BrokerDisconnectedError("session absente")
    else:
        chain.on_prepare = lambda: chain.clock.advance(31)
    chain.step()
    [status] = chain.statuses()
    assert status in CERTAIN and chain.received == []
    chain.on_prepare, chain.refusals, chain.says = (lambda: None), (), DONE
    assert chain.step() is ExitAct.TRIED
    assert chain.statuses() == [status, S.FILLED] and len(chain.received) == 1


class SignedInMemory(MemoryStore):
    """Ce que la vraie base fait en une transaction : la commande signée, et son premier état."""

    def __init__(self, commands: Commands) -> None:
        super().__init__([])
        self._commands = commands

    def put(self, item: Any, *, connection: Any) -> None:
        super().put(item, connection=connection)
        self._commands.add(item)


def test_a_close_the_gateway_never_took_is_replaced_only_once_written_as_expired(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """La base a gardé la commande signée, puis n'a plus répondu : rien n'est parti, et son état reste ``PENDING``.
    L'échéance passée ne suffit pas : il faut ``EXPIRED``, que le balayage écrit et qui est définitif."""
    chain = Chain()
    store = SignedInMemory(chain.commands)
    monkeypatch.setattr(exit_issuance, "ContractStore", lambda engine: store)
    chain.issuer = ExitIssuer(
        cast(Engine, MemoryEngine([])),
        audit=AuditLog(tmp_path / "audit.jsonl", chain.clock, actor="control"),
        book=BookNoter(chain.recovery),
        read=chain.commands.moves.get,
        keyring=RING,
        binding=replace(BINDING, magic=MAGIC),
        settings=SETTINGS,
    )
    chain.owe()
    chain.commands.mute = True
    assert chain.step() is ExitAct.BLOCKED
    chain.commands.mute = False
    for seconds in HOURS:
        assert chain.step(seconds) is ExitAct.BLOCKED
    assert chain.statuses() == [S.PENDING] and chain.received == []
    [first] = chain.signed_closes
    assert chain.clock.now() > first.expires_at
    chain.commands.move(first.command_id, S.PENDING, S.EXPIRED, "échue")
    assert chain.step() is ExitAct.TRIED
    assert chain.statuses() == [S.EXPIRED, S.FILLED] and len(chain.received) == 1
    with pytest.raises(TransitionError):
        chain.dispatcher.dispatch(first)  # définitif : même remise de nouveau, elle ne part plus
    assert len(chain.received) == 1
