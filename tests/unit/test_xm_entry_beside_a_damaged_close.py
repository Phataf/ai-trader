"""Une intention traverse le service XM assemblé, jugée par le vrai juge, à côté d'une fermeture abîmée.

Vrais : tout ce que l'assemblage branche, la file, les faits lus, **le juge avec ses deux moteurs, risque et
conformité**, le registre, le carnet des sorties, la signature, la passerelle et le courtier factice. **Fictifs : la
base**, en mémoire avec ses refus, et les faits qui n'ont pas de source ici : le mandat, le calendrier, les coûts, le
statut de la stratégie.

La fermeture abîmée est partie sans issue connue, puis son texte ne correspond plus à son empreinte. La base refuse
alors toute lecture qui la touche. Un texte qui n'est plus du JSON toucherait tout le compte : ce cas n'est pas joué
ici.

La durée se compte à l'horloge factice, un passage toutes les deux secondes. Résultat ``SIMULATED``, qui ne dit rien
d'un compte XM.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from contextlib import nullcontext
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path as FsPath
from typing import Any, cast
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from tests.control_path_support import MAGIC, OPENED, TERMINAL_STATES
from tests.control_service_support import CALENDAR, LIMITS, PLENTY, MemoryRegister, measures
from tests.factories import intent
from tests.fake_broker_support import FX
from tests.simulation_support import SESSION, session_mandate
from tests.unit.test_compliance_rules import POLICY, FakeBudget
from tests.unit.test_risk_engine import FINGERPRINT
from tests.unit.test_risk_rules import event, status
from tests.unit.test_xm_assembly import ENOUGH, Sent, sent
from tests.unit.test_xm_connection import ACCOUNT
from tests.unit.test_xm_entry_through_the_service import (
    JUDGED,
    OPENING,
    SETTINGS,
    EntryService,
    EntryWorld,
    entries,
)
from tests.unit.test_xm_recovery_fake_broker import SignedInBase
from traderia.config.accounts import ExpectedAccounts
from traderia.control import exit_issuance, issuance
from traderia.control.compliance.assemble import IntentHistory
from traderia.control.compliance.instruments import DeclaredInstruments
from traderia.control.risk.assemble import (
    CalendarReading,
    ExitsDue,
    IntegrityReading,
    KillSwitchReading,
    MandateReading,
    UnsettledEntries,
)
from traderia.control.risk.engine import RiskInputCode
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.control_service.judge import EntryJudge, JudgeSettings
from traderia.control_service.outcomes import Judged, Judgement, NotJudged, NotJudgedCode, Refreshed
from traderia.control_service.ports import ControlFacts, RegisterFacts, RegisterReading
from traderia.control_service.refresh import RegisterRefresher
from traderia.control_service.register import RegisterKeeper
from traderia.control_service.startup import ServiceAccounts
from traderia.control_service.unsettled import SignedEntry, unsettled_entries
from traderia.control_service.xm_loop import XmState
from traderia.control_service.xm_symbol_turns import SymbolTurns
from traderia.core.contracts import (
    FinancialCycle,
    HoldingRules,
    LedgerEntry,
    ManagementCommand,
    MandateLedgerState,
    ServerClockSample,
    Side,
    StrategyHorizon,
    TradeIntent,
    TradingMode,
)
from traderia.core.contracts.enums import (
    AssetClass,
    CommandStatus,
    ComplianceStatus,
    CycleKind,
    RiskDecisionStatus,
)
from traderia.core.ids import order_comment, uuid7
from traderia.core.ports import DealReasonRaw
from traderia.core.provenance import EnvironmentKind
from traderia.core.status_journal import VerifiedStatus
from traderia.cycles.deals import AccountKey, opening_entry
from traderia.cycles.schedule import cycle_window
from traderia.mt5.fake_broker import Timeout
from traderia.mt5.quota_patience import BRIEF
from traderia.mt5.timestamps import TimestampConvention, TimestampNormalizer
from traderia.runtime.broker import BrokerFactsReader
from traderia.runtime.xm_assembly import EntryWay
from traderia.runtime.xm_facts import XmFacts
from traderia.runtime.xm_intents import Interruptions, XmIntents
from traderia.runtime.xm_next_intent import EntryFacts
from traderia.storage.db.records import RecordIntegrityError
from traderia.storage.db.signed_entries import SignedEntryRecord

__all__ = ["sent"]  # la même mesure des demandes parties que les autres essais de l'assemblage

pytestmark = pytest.mark.unit

S = CommandStatus
NEAR = Decimal("1.09950")  # 0,60 USD de risque pour 0,01 lot : le mandat permet 2 USD
COST = Decimal(10)  # par lot, déclaré
HELD_FOR = 5  # passages où l'intention attend derrière la porte de la boucle
SOON = timedelta(seconds=60)
DAMAGE = "management_commands : contenu différent de son empreinte"
SIMULATION = EnvironmentKind.SIMULATION
ACCOUNTS = ServiceAccounts(ExpectedAccounts(refs=frozenset({SESSION}), templates=()))


class SomeDamagedCloses(SignedInBase):
    """Les fermetures signées. Une ligne abîmée fait échouer toute la lecture de sa position."""

    def __init__(self, world: JudgedWorld) -> None:
        super().__init__(world)
        self.damaged: set[UUID] = set()

    def position_closes(
        self, account_ref: str, position_ticket: int, *, connection: Any
    ) -> tuple[ManagementCommand, ...]:
        found = super().position_closes(account_ref, position_ticket, connection=connection)
        if any(one.command_id in self.damaged for one in found):
            raise RecordIntegrityError(DAMAGE)
        return found


class JudgedWorld(EntryWorld):
    """Le mandat ferme toute position dès sa première lecture : la sortie est due, et son stop reste posé. Sinon, le
    juge refuserait pour le stop manquant, avant de regarder la sortie."""

    def __init__(self, tmp_path: FsPath) -> None:
        super().__init__(tmp_path)
        self.base_closes = SomeDamagedCloses(self)
        self.signed = self.base_closes
        self.mandate = session_mandate(
            issued_at=OPENED - timedelta(days=2),
            valid_from=OPENED - timedelta(days=1),
            valid_until=OPENED + timedelta(days=60),
            cycle=FinancialCycle(kind=CycleKind.WEEKLY, starts_at=OPENED),
            allowed_asset_classes=(AssetClass.FX_MAJOR,),
            holding=HoldingRules(weekend_positions_allowed=True, max_holding_days=0),
        )
        window = cycle_window(self.mandate.cycle, first_start=OPENED, at=OPENED, calendar=CALENDAR)
        assert window is not None
        key = AccountKey(account_ref=SESSION, login=ACCOUNT.login, server=ACCOUNT.server, currency="USD")
        self.ledger = MemoryRegister(
            opening_entry(mandate=self.mandate, account=key, window=window, opened_at=OPENED, recorded_at=OPENED)
        )

    def opens(self, stop_loss: Decimal | None = NEAR) -> int:
        """Une position du programme, telle que le registre la reconnaît : ouverte par un ordre, son entrée signée."""
        command_id = uuid7()
        ticket = self.broker.inject_position(
            FX,
            Side.BUY,
            Decimal("0.01"),
            stop_loss=stop_loss,
            magic=MAGIC,
            comment=order_comment(command_id),
            reason=DealReasonRaw.EXPERT,
        )
        self.known.append(
            SignedEntryRecord(
                command_id=command_id,
                symbol=FX,
                side=Side.BUY,
                volume_lots=Decimal("0.01"),
                stop_loss=NEAR,
                order_tickets=frozenset({ticket}),
            )
        )
        return ticket

    def asks(self, symbol: str = FX) -> TradeIntent:
        now = self.clock.now()
        wanted = intent(
            account_ref=SESSION,
            symbol=symbol,
            stop_loss=NEAR,
            take_profit=None,
            created_at=now,
            expires_at=now + timedelta(seconds=60),
        )
        self.store.rows[(TradeIntent, wanted.intent_id)] = wanted
        self.comes_back(wanted)
        return wanted

    def owners(self) -> dict[UUID, str]:
        """Le mandat de chaque entrée signée du compte."""
        signed = {one.command_id for one in self.known} | {one.command_id for one in self.entry_commands()}
        return dict.fromkeys(signed, self.mandate.mandate_id)

    def named(self, comment: str) -> UUID | None:
        return next((one for one in self.owners() if order_comment(one) == comment), None)


class Ports:
    """Ce que le vrai juge lit hors du courtier. Les sorties dues viennent du vrai carnet, l'arrêt d'urgence de ses
    vrais fichiers ; les autres faits sont déclarés ici."""

    def __init__(self, service: JudgedService) -> None:
        self._service, self._world = service, service.judged_world

    def control_facts(self, intent: TradeIntent, symbols: frozenset[str]) -> ControlFacts:
        world, now = self._world, self._world.clock.now()
        return ControlFacts(
            mandate=MandateReading(mandate=world.mandate, sha256=FINGERPRINT),
            command_owners=world.owners(),
            kill_switch=KillSwitchReading(account_ref=SESSION, state=world.kill_switch.state(SESSION), read_at=now),
            integrity=IntegrityReading(allows_new_risk=True, checked_at=now),
            calendar=CalendarReading(
                captured_at=now, events=(event(time_utc=now + timedelta(hours=6), captured_at=now),)
            ),
            measures=self._measures(symbols),
            history=IntentHistory(
                since=OPENED,
                intents=tuple(world.store.of(TradeIntent)),
                commanded=frozenset(one.intent_id for one in world.entry_commands()),
            ),
        )

    def register_facts(self, account_ref: str, symbols: frozenset[str]) -> RegisterFacts:
        return RegisterFacts(
            mandate=self._world.mandate,
            command_owners=self._world.owners(),
            measures=self._measures(symbols),
            mandate_expired=False,
        )

    def _measures(self, symbols: frozenset[str]) -> dict[str, Any]:
        now = self._world.clock.now()
        return {one: measures(one, account_ref=SESSION, measured_at=now, cost_per_lot=COST) for one in symbols}

    def unsettled_entries(self, account_ref: str, *, as_of: datetime) -> UnsettledEntries:
        moves = self._world.moves
        known = [
            SignedEntry(
                command_id=one.command_id,
                settled_at=moves[one.command_id].at if moves[one.command_id].status in TERMINAL_STATES else None,
            )
            for one in self._world.entry_commands()
        ]
        return unsettled_entries(known, as_of=as_of, read_at=self._world.clock.now())

    def exits_due(self, account_ref: str, *, as_of: datetime) -> ExitsDue | None:
        return self._service.recovery.exits_due(account_ref, as_of=as_of)

    def verified_status(
        self, strategy_id: str, version: str, public_keys: Mapping[str, Ed25519PublicKey]
    ) -> VerifiedStatus:
        return status()

    def registered_horizon(self, strategy_id: str, version: str) -> StrategyHorizon:
        return StrategyHorizon.INTRADAY

    def register(self, account_ref: str, mandate_id: str) -> RegisterReading:
        return self._world.ledger.reading()

    def record(self, entries: Sequence[LedgerEntry], state: MandateLedgerState, *, after: datetime | None) -> None:
        self._world.ledger.record(entries, state, after=after)


class NotedJudge(EntryJudge):
    """Le vrai juge ; chaque jugement rendu est gardé pour l'essai."""

    def __init__(self, **parts: Any) -> None:
        super().__init__(**parts)
        self.given: list[Judgement] = []

    def judge(self, intent: TradeIntent) -> Judgement:
        found = super().judge(intent)
        self.given.append(found)
        return found


class JudgedService(EntryService):
    """Un lancement où le vrai juge décide. Relire la commande abîmée par son numéro lève, comme la vraie base."""

    def __init__(self, world: JudgedWorld) -> None:
        self.judged_world = world
        self.ports = Ports(self)
        self.keeper = RegisterKeeper(port=self.ports, clock=world.clock, calendar=CALENDAR, limits=LIMITS)
        super().__init__(world)

    @property
    def recovery(self) -> ExitRecovery:
        """Le carnet que la boucle assemblée tient, jamais une copie."""
        found = cast(Any, self.made.loop)._steps._parts.exits._parts.recovery
        assert isinstance(found, ExitRecovery)
        return found

    def _command(self, command_id: UUID) -> Any:
        if command_id in self.judged_world.base_closes.damaged:
            raise RecordIntegrityError(DAMAGE)
        return super()._command(command_id)

    def _build(self, way: EntryWay) -> XmIntents:
        self.entry_file = super()._build(way)
        return self.entry_file

    def _judge_of(self, way: EntryWay, facts: EntryFacts, _watch: Interruptions) -> EntryJudge:
        self.real = NotedJudge(
            accounts=ACCOUNTS,
            broker=facts,
            control=self.ports,
            statuses=self.ports,
            horizons=self.ports,
            owner_keys={},
            register=self.keeper,
            budget=FakeBudget(PLENTY),
            clock=self.judged_world.clock,
            settings=JudgeSettings(environment=SIMULATION, policy=POLICY, risk=way.risk),
            instruments=DeclaredInstruments({SESSION: {FX: "fx:EUR/USD"}}),
        )
        return self.real

    def _facts_of(self, way: EntryWay, watch: Interruptions) -> EntryFacts:
        world = self.judged_world
        return XmFacts(
            way.reads,
            watch=watch,
            brief=way.brief,
            entry_reads=nullcontext,
            prices=way.prices,
            price_interval=timedelta(seconds=1),
            turns=SymbolTurns(
                limit=SETTINGS.facts_max_age,
                reading=BRIEF,
                judging=BRIEF,
                most=SETTINGS.most_symbols,
                monotonic=self.monotonic,
            ),
            held=way.held,
            clock=world.clock,
            normalizer=way.normalizer,
            resolve_command=world.named,
            guardian_magic=None,
            server_clock=self._server_clock,
            other_accounts=None,
        )

    def _server_clock(self) -> ServerClockSample:
        now = self.judged_world.clock.now()
        return ServerClockSample(
            account_ref=SESSION, measured_at_utc=now, server_time_raw=int(now.timestamp()), offset_seconds=0
        )

    def opens_the_register(self) -> None:
        """Le premier état du registre s'écrit avant toute position : sans lui, le juge refuserait pour cette raison."""
        world = self.judged_world
        reader = BrokerFactsReader(
            account_ref=SESSION,
            broker=world.broker,
            clock=world.clock,
            mode=TradingMode.DEMO,
            normalizer=TimestampNormalizer(SESSION, TimestampConvention.UTC),
            resolve_command=world.named,
            guardian_magic=None,
            server_clock=self._server_clock,
            other_accounts=None,
            always_read=frozenset({FX}),
        )
        refresher = RegisterRefresher(
            accounts=ACCOUNTS,
            broker=reader,
            control=self.ports,
            register=self.keeper,
            environment=SIMULATION,
            rewrite_after_seconds=60,
        )
        written = refresher.refresh(SESSION)
        assert isinstance(written, Refreshed), written

    def loses_a_close(self) -> tuple[int, UUID]:
        """Une position dont la fermeture part, sans réponse et sans effet : son issue reste inconnue."""
        world = self.judged_world
        ticket = world.opens()
        world.broker.script_send(Timeout(executed=False))
        for _ in range(ENOUGH):
            self.passes(1)
            unknown = [one for one, reading in world.moves.items() if reading.status is S.UNKNOWN]
            if unknown:
                [command_id] = unknown
                return ticket, command_id
        pytest.fail(f"aucune fermeture sans réponse en {ENOUGH} passages")

    def seconds_to_close(self, ticket: int) -> float:
        """De l'ouverture de la position, dont la sortie est due aussitôt, à sa disparition chez le courtier."""
        since = self.monotonic()
        for _ in range(ENOUGH):
            self.passes(1)
            if ticket not in self.judged_world.held():
                return self.monotonic() - since
        pytest.fail(f"la fermeture voisine n'est pas partie en {ENOUGH} passages")

    def past_the_gate(self) -> None:
        """La porte de la boucle écartée : la même file, les mêmes faits lus, le même juge. Ce que lui seul retient."""
        for _ in range(JUDGED + 3):
            self.passes(1)
            self.entry_file.take()
            if self.real.given:
                return
        pytest.fail("le vrai juge n'a pas été appelé")


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, tmp_path: FsPath) -> JudgedWorld:
    built = JudgedWorld(tmp_path)
    monkeypatch.setattr(exit_issuance, "ContractStore", lambda engine: built.base_closes)
    monkeypatch.setattr(issuance, "ContractStore", lambda engine: built.store)
    return built


def launched(world: JudgedWorld) -> JudgedService:
    service = JudgedService(world)
    service.passes(OPENING)
    return service


def first_launch(world: JudgedWorld) -> JudgedService:
    """Les entrées ouvertes, sans aucune position : sans cela, « rien n'est parti » ne prouverait rien."""
    service = launched(world)
    assert service.state is XmState.OPEN
    service.opens_the_register()
    return service


def again(world: JudgedWorld) -> JudgedService:
    """Le programme s'arrête sans rien écrire ; un autre prend son bail, une fois libre."""
    world.clock.advance(60)
    return launched(world)


def told(case: str, facts: Mapping[str, object]) -> None:
    """Le constat, dans la sortie de l'essai (``-rP``), écrit avant toute vérification."""
    sys.stdout.write("".join(f"AJ56 {case} | {name} : {fact}\n" for name, fact in facts.items()))


def why(found: Sequence[Judgement]) -> list[str]:
    """Chaque jugement : ce qu'il décide, et les règles qui refusent ; ou ce qui a empêché de juger."""
    said: list[str] = []
    for one in found:
        if isinstance(one, NotJudged):
            said.append(f"{one.code.value}/{None if one.cause is None else one.cause.value}")
            continue
        failed = [check.rule_id for check in (*one.risk.checks, *one.compliance.checks) if not check.passed]
        said.append(f"{one.risk.status.value}/{one.compliance.status.value} {failed}")
    return said


RESTARTED = pytest.mark.parametrize("restarted", [False, True], ids=["meme-service", "apres-redemarrage"])


@RESTARTED
def test_without_any_damage_the_real_judge_lets_one_entry_leave(
    world: JudgedWorld, sent: Sent, restarted: bool
) -> None:
    """Le témoin : le même parcours, sans ligne abîmée. L'entrée attend la fin prouvée de la fermeture, puis part."""
    service = first_launch(world)
    if restarted:
        service = again(world)
        assert service.state is XmState.OPEN
    neighbour = world.opens()
    closed_in = service.seconds_to_close(neighbour)
    wanted = world.asks()
    for _ in range(ENOUGH):
        if world.outcomes.of(wanted) is not None:
            break
        service.passes(1)
    told(
        f"témoin, redémarrage={restarted}",
        {
            "entrées parties": len(entries(sent)),
            "demandes parties": len(sent.requests),
            "état de l'entrée": world.status_of(wanted),
            "jugement": why(service.real.given),
            "durée de la fermeture voisine": f"{closed_in} s",
        },
    )
    [judged] = service.real.given
    assert isinstance(judged, Judged)
    assert (judged.risk.status, judged.compliance.status) == (RiskDecisionStatus.APPROVED, ComplianceStatus.ALLOWED)
    [request] = entries(sent)
    assert (request.symbol, request.volume, request.stop_loss) == (FX, judged.risk.volume_lots, NEAR)
    assert world.status_of(wanted) is S.FILLED and sent.closes()[neighbour] == 1


@RESTARTED
def test_beside_a_damaged_close_no_entry_leaves_and_another_close_does(
    world: JudgedWorld, sent: Sent, restarted: bool
) -> None:
    service = first_launch(world)
    lost, command_id = service.loses_a_close()
    assert sent.closes() == {lost: 1}
    world.base_closes.damaged.add(command_id)
    due_since = service.monotonic()
    if restarted:
        service = again(world)

    neighbour = world.opens()
    closed_in = service.seconds_to_close(neighbour)
    wanted = world.asks()
    service.passes(HELD_FOR)
    judged_by_the_loop = len(service.real.given)
    left_in_the_queue = not world.queue.claimed
    doubts, state = service.made.loop._steps.entry_doubts(), service.state

    service.past_the_gate()
    service.passes(HELD_FOR)
    told(
        f"fermeture abîmée, redémarrage={restarted}",
        {
            "entrées parties": len(entries(sent)),
            "fermetures parties": dict(sent.closes()),
            "état du service": state,
            "état de la fermeture abîmée": world.moves[command_id].status,
            "état de l'entrée": world.status_of(wanted),
            "portes de la boucle": doubts,
            "jugements demandés par la boucle": judged_by_the_loop,
            "jugement": why(service.real.given),
            "durée de la fermeture voisine": f"{closed_in} s",
            "fermeture abîmée due depuis": f"{service.monotonic() - due_since} s",
        },
    )
    assert entries(sent) == [] and world.status_of(wanted) is None
    assert sent.closes() == {lost: 1, neighbour: 1}  # la fermeture abîmée n'est jamais renvoyée
    assert world.held() == {lost} and world.moves[command_id].status is S.UNKNOWN
    assert timedelta(seconds=closed_in) < SOON
    # la boucle la retient d'abord, sans rien réclamer
    assert state is not XmState.OPEN and "EXIT_DUE" in doubts
    assert judged_by_the_loop == 0 and left_in_the_queue
    # le vrai juge, à lui seul, la refuse aussi
    [refused] = service.real.given
    assert isinstance(refused, NotJudged)
    assert (refused.code, refused.cause) == (NotJudgedCode.RISK_INPUT_UNKNOWN, RiskInputCode.EXIT_DUE)
    assert world.code_of(wanted) == NotJudgedCode.RISK_INPUT_UNKNOWN.value
