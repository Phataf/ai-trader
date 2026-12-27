"""Un week-end sur ``FakeBroker`` : la fermeture du vendredi est signée par l'émetteur des sorties, puis envoyée par le
vrai répartiteur, comme le ferait le service simulé.

Vrais : la boucle, le carnet des sorties, la règle du mandat, la lecture des positions, l'émetteur des sorties (clé,
liaison du compte, garde contre une seconde fermeture), le répartiteur et le courtier factice. Le pas « sortie due »
de la boucle est ``SignedExitSender`` : il suit l'avis de ``next_step``, et ne signe que sur ``ISSUE``.

Fictifs : la base de l'émetteur (``MemoryStore``, comme ses propres tests) et le journal des commandes du banc. Le
service écrit la commande au journal dans la même transaction que la signature ; ici, l'envoi l'y inscrit juste
avant le répartiteur. Résultat ``SIMULATED``, qui ne mesure rien.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path as FsPath
from typing import cast
from uuid import UUID

import pytest
from sqlalchemy import Engine
from structlog.testing import capture_logs

from tests.control_path_support import MAGIC, RING, Path
from tests.control_service_support import A
from tests.fake_broker_support import GOLD, LOGIN, OFFSET_SECONDS, SERVER
from tests.unit.test_control_exit_issuance import MemoryEngine, MemoryStore
from traderia.control import exit_issuance
from traderia.control.commands import AccountBinding, CommandSettings
from traderia.control.exit_book import MemoryExitDutyStore
from traderia.control.exit_issuance import ExitIssuer
from traderia.control.risk.rules import RiskSettings
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.control_service.loop import (
    DueExit,
    Intake,
    LoopSettings,
    PassReport,
    QuoteReading,
    Quotes,
    SimulatedAccountLoop,
    Step,
    due_closes,
)
from traderia.control_service.mandate_exits import MandateExits
from traderia.core.contracts import ManagementCommand, SymbolSpec, TradingMode
from traderia.core.contracts.enums import CommandStatus, ManagementAction, ManagementReason
from traderia.core.provenance import EnvironmentKind
from traderia.mt5 import translate
from traderia.mt5.fake_broker import LoseResponse, Timeout
from traderia.runtime.exit_sending import BookNoter, SignedExitSender
from traderia.runtime.exits import ExitPositionsFeed
from traderia.storage.audit import AuditLog

pytestmark = pytest.mark.unit

CUTOFF = datetime(2027, 1, 8, 18, 0, tzinfo=UTC)  # vendredi, règle par défaut du mandat
REOPENING = datetime(2027, 1, 10, 22, 0, tzinfo=UTC)
PASS = 2  # secondes entre deux passages
BINDING = AccountBinding(
    account_ref=A, mode=TradingMode.DEMO, expected_login=LOGIN, expected_server=SERVER, magic=MAGIC
)
"""La même liaison signe l'entrée du banc, la fermeture, et dit au mandat quelles positions sont les nôtres."""


class Weekend:
    """Une position ouverte le lundi par une entrée signée, puis une boucle de passages autour du vendredi soir."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: FsPath) -> None:
        self.path = Path()
        self.path.enter()
        (held,) = self.path.broker.positions()
        self.ticket, self.magic = held.ticket, held.magic
        self.clock = self.path.clock
        self.recovery = ExitRecovery(MemoryExitDutyStore(), self.clock, accounts=frozenset({A}))
        self.store = MemoryStore([])
        monkeypatch.setattr(exit_issuance, "ContractStore", lambda engine: self.store)
        issuer = ExitIssuer(
            cast(Engine, MemoryEngine([])),
            audit=AuditLog(tmp_path / "audit.jsonl", self.clock, actor="control"),
            book=BookNoter(self.recovery),
            read=self.path.journal.moves.get,
            keyring=RING,
            binding=BINDING,
            settings=CommandSettings(),
        )
        self.sent: list[ManagementCommand] = []
        self.sender = SignedExitSender(
            account_ref=A,
            recovery=self.recovery,
            broker=self.path.broker,
            spec=self._spec,
            issuer=issuer,
            send=self._send,
            read=self.path.journal.moves.get,
            clock=self.clock,
        )
        self.exits = MandateExits(
            self.recovery,
            account_ref=A,
            magic=BINDING.magic,
            mandate=lambda: self.path.settings.mandate,
            settings=RiskSettings(),
            clock=self.clock,
        )
        self.feed = ExitPositionsFeed(
            recovery=self.recovery,
            reader=self.path.broker,
            account_ref=A,
            clock=self.clock,
            monotonic=lambda: self.clock.now().timestamp(),
        )
        self.priced = True
        self.last_price = self.clock.now()
        self.loop = SimulatedAccountLoop(
            self,
            environment=EnvironmentKind.SIMULATION,
            account_ref=A,
            settings=LoopSettings(
                quote_max_age=timedelta(seconds=10),
                rebuild_retry=timedelta(seconds=5),
                set_aside_retry=timedelta(seconds=60),
                sweep_period=timedelta(seconds=10),
                integrity_period=timedelta(seconds=600),
                max_intents_per_pass=1,
            ),
            clock=self.clock,
            monotonic=lambda: self.clock.now().timestamp(),
        )

    # --- banc

    def to(self, at: datetime) -> None:
        self.clock.advance((at - self.clock.now()).total_seconds())

    def run(self, passes: int) -> list[PassReport]:
        reports = []
        for _ in range(passes):
            reports.append(self.loop.run_once())
            self.clock.advance(PASS)
        return reports

    def held(self) -> frozenset[int]:
        return frozenset(position.ticket for position in self.path.broker.positions())

    def _spec(self, symbol: str) -> SymbolSpec | None:
        broker, at = self.path.broker, self.clock.now()
        return translate.symbol_spec(
            broker.symbol_info(symbol),
            server=SERVER,
            captured_at=at,
            source=broker,
            mode=TradingMode.DEMO,
            account_ref=A,
        )

    def _send(self, command: ManagementCommand) -> None:
        self.path.journal.add(command)  # le service l'écrit avec la signature ; le banc, juste avant l'envoi
        self.sent.append(command)
        self.path.dispatcher().dispatch(command)

    # --- pas de la boucle

    def push_quotes(self) -> QuoteReading:
        if self.priced:
            self.path.broker.push_tick(GOLD, Decimal("2000.00"), Decimal("2000.20"))
            self.last_price = self.clock.now()
            return QuoteReading(state=Quotes.CURRENT, last_quote_at=self.last_price)
        return QuoteReading(state=Quotes.CLOSED, last_quote_at=self.last_price)

    def rebuild(self) -> bool:
        return self.recovery.rebuild()

    def sweep(self) -> bool:
        return True

    def read_positions(self) -> bool:
        return self.feed.read()

    def due_exits(self) -> tuple[DueExit, ...] | None:
        return due_closes(self.recovery, A)

    def decide_exits(self) -> bool:
        broker, normalizer = self.path.broker, self.path.normalizer
        states = (translate.position_state(p, normalizer, source=broker) for p in broker.positions())
        return self.exits.decide(states, server_offset_seconds=OFFSET_SECONDS)

    def act_on_exit(self, due: DueExit) -> bool:
        return self.sender.act(due)

    def settle_unknown(self) -> bool:
        return True

    def exits_open(self) -> bool:
        return self.recovery.book is not None

    def entries_open(self) -> bool:
        return False  # aucune entrée ici : seule la sortie est jugée

    def check_integrity(self) -> bool:
        return True

    def refresh_register(self) -> bool:
        return True

    def take_intent(self) -> Intake:
        return Intake.EMPTY

    def write_snapshot(self) -> bool:
        return True

    def beat(self, *, healthy: bool) -> bool:
        return True

    def unsettled_commands(self) -> tuple[UUID, ...] | None:
        return ()


def test_the_friday_close_is_signed_once_and_filled_on_the_fake_broker(
    monkeypatch: pytest.MonkeyPatch, tmp_path: FsPath
) -> None:
    weekend = Weekend(monkeypatch, tmp_path)
    weekend.to(CUTOFF - timedelta(seconds=PASS))
    reports = weekend.run(12)

    (close,) = weekend.sent
    assert (close.reason, close.action, close.position_ticket) == (
        ManagementReason.HOLDING_RULE,
        ManagementAction.CLOSE,
        weekend.ticket,
    )
    assert close.created_at == CUTOFF
    assert weekend.store.stored == [close]  # signé une fois, envoyé une fois
    assert weekend.path.journal.status(close.command_id) is CommandStatus.FILLED
    assert weekend.held() == frozenset()
    assert weekend.path.broker.send_count == 2  # l'entrée du lundi, puis la fermeture
    assert all(Step.EXITS not in report.failed for report in reports)


def test_our_own_signed_entry_is_never_called_foreign(monkeypatch: pytest.MonkeyPatch, tmp_path: FsPath) -> None:
    weekend = Weekend(monkeypatch, tmp_path)
    assert weekend.magic == BINDING.magic
    weekend.to(CUTOFF - timedelta(seconds=PASS))
    with capture_logs() as logs:
        weekend.run(3)
    assert not [log for log in logs if log["event"] == "mandate_exits.foreign_position"]
    assert [command.position_ticket for command in weekend.sent] == [weekend.ticket]


def test_without_a_price_nothing_is_signed_until_the_first_price(
    monkeypatch: pytest.MonkeyPatch, tmp_path: FsPath
) -> None:
    weekend = Weekend(monkeypatch, tmp_path)
    weekend.to(CUTOFF - timedelta(seconds=PASS))
    weekend.run(1)
    weekend.priced = False
    weekend.run(3)
    weekend.to(REOPENING)
    weekend.run(1)
    assert weekend.sent == [] and weekend.store.stored == []
    assert weekend.held() == {weekend.ticket}

    weekend.priced = True
    first_price = weekend.clock.now()
    weekend.run(12)
    assert [command.created_at for command in weekend.sent] == [first_price]
    assert weekend.held() == frozenset()


def test_an_unknown_close_that_did_not_execute_is_never_signed_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: FsPath
) -> None:
    weekend = Weekend(monkeypatch, tmp_path)
    weekend.to(CUTOFF - timedelta(seconds=PASS))
    weekend.path.broker.script_send(Timeout(executed=False))
    weekend.run(40)  # 80 s : au-delà de l'attente la plus longue entre deux essais

    (close,) = weekend.sent
    assert weekend.store.stored == [close]
    assert weekend.path.journal.status(close.command_id) is CommandStatus.UNKNOWN
    assert weekend.held() == {weekend.ticket}  # toujours ouverte : seule la réconciliation dira quoi faire
    assert weekend.path.broker.send_count == 2


def test_a_lost_answer_on_an_executed_close_signs_nothing_more(
    monkeypatch: pytest.MonkeyPatch, tmp_path: FsPath
) -> None:
    weekend = Weekend(monkeypatch, tmp_path)
    weekend.to(CUTOFF - timedelta(seconds=PASS))
    weekend.path.broker.script_send(LoseResponse())
    weekend.run(40)

    (close,) = weekend.sent
    assert weekend.store.stored == [close]
    assert weekend.path.journal.status(close.command_id) is CommandStatus.UNKNOWN
    assert weekend.held() == frozenset()
    assert weekend.path.broker.send_count == 2
