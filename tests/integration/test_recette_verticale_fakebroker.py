"""Recette verticale sur le courtier factice (livrable 4 ; note de conception v1, eb52fedf…, validée par Principal).

Un seul parcours, de la stratégie à la lecture par l'API, avec les vrais composants :

1. ``traderia.runtime`` : ``BrokerFactsReader`` lit le courtier factice pour le jugement (ADR 0044) ;
2. stratégie déterministe : les ordres de recette (``AcceptanceOrders``), sur les barres lues du courtier ;
3. ``TradeIntent`` rangée par son auteur (rôle ``tia_strategy``) avant toute commande ;
4. vrais Risk Engine et Compliance Engine, par ``EntryJudge`` ;
5. ``OrderCommand`` émise par ``CommandIssuer`` sur PostgreSQL, signée en HMAC avec une clé générée ici, en mémoire,
   jamais écrite ni versionnée ;
6. envoi par ``Dispatcher`` et ``prepare_request`` au ``FakeBroker`` ;
7. issues REJECTED, PARTIALLY_FILLED (reliquat annulé par le courtier, IOC) et FILLED ;
8. réconciliation d'une issue inconnue (réponse perdue) par l'historique du courtier : ``reconcile``,
   ``OutstandingBook``, ``Dispatcher.settle`` ;
9. audit chaîné sur PostgreSQL (``audit_events``) ;
10. lecture par l'API locale : ``GET /api/v1/integrity``.

Calendrier (AC1-23) : absent puis périmé, toute entrée est refusée ; une sortie protectrice reste acceptée et envoyée.

Constats (manques notés, non corrigés ici ; aucune ligne de ``src`` n'est touchée) :

- C1 : aucun symbole de référence quand le compte est vide (correction n° 97 à venir) : le rafraîchissement du registre
  sur un compte vide rend ``NotRefreshed(ACCOUNT)`` ; ici, le registre est un port de test en mémoire ;
- C2 : faits de contrôle, horizon, budget, statut et registre sans adaptateur de production : ports de test en mémoire
  (banc ``tests/control_path_support``) ;
- C3 : journal des commandes sans implémentation PostgreSQL : l'état des commandes vit en mémoire ;
- C5 : une émission réussie n'est pas auditée, seuls les refus le sont ;
- C6 : l'API ne lit ni commandes, ni ordres, ni positions : seule l'intégrité de l'audit se lit ;
- C7 : aucun producteur du calendrier : il est donné par le test ;
- gardien : aucun gardien réel. Chaque entrée passe par le vrai ``EntryGate``, sur les fichiers du gardien simulé du
  banc, qui publie son état juste avant chaque lecture (limite écrite dans ``tests/control_path_support``) ;
- C9, corrigé (ADR 0045) : une réponse perdue sur une exécution partielle se réconcilie en PARTIALLY_FILLED ; le
  reliquat étant clos chez le courtier (IOC), le résultat est final et la commande passe à PARTIALLY_FILLED ;
- C10 : un ordre de recette a le volume minimal du symbole (règle T1) ; un partiel n'existe donc que si le pas du
  symbole est plus fin que ce minimum, et il laisse une position sous le minimum, que la sortie ferme entière. Le banc
  prend un pas de 0,001 lot pour l'obtenir ; sur un symbole au pas égal au minimum, aucun partiel d'un ordre de
  recette n'est possible.

Tourne seulement dans le créneau D14 de Principal (PostgreSQL de test jetable, jamais ``traderia-pg16``). Tout est
``SIMULATED`` : aucune valeur XM, aucune mesure, aucun gain.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from tests.control_path_support import COMMISSION, OPENED, PREPARATION, PathSettings, path_mandate
from tests.factories import HMAC_KEY_ID, management
from tests.fake_broker_support import LOGIN, PASSWORD, SERVER, START, account, fx_symbol
from tests.modification_support import no_previous_modification
from tests.pg_support import PgTestDatabase
from tests.unit.test_risk_rules import event
from tests.unit.test_strategies_acceptance_path import EURUSD, SIM, R, RecettePath, View, book_of
from traderia.api import read as api_read
from traderia.api.accounts import DeclaredAccounts
from traderia.api.app import API_PREFIX, create_app
from traderia.api.schemas import Availability, ChainState
from traderia.api.views import Assembler
from traderia.control.commands import AccountBinding, CommandSettings
from traderia.control.exits import ExitStep
from traderia.control.issuance import CommandIssuer
from traderia.control.keys import HmacKeyRing
from traderia.control.risk.assemble import CalendarReading
from traderia.control.risk.rules import RULE_CALENDAR
from traderia.control_service.outcomes import Judged
from traderia.control_service.ports import BrokerFacts, ControlFacts
from traderia.core.contracts import (
    Approach,
    AssetClass,
    Bar,
    KillSwitchLevel,
    KillSwitchState,
    ManagementCommand,
    ManagementReason,
    OrderCommand,
    ServerClockSample,
    Side,
    TradeIntent,
    TradingMode,
)
from traderia.core.contracts.enums import CommandStatus, ComplianceStatus, RiskDecisionStatus
from traderia.core.ports import BrokerOrderType, BrokerPort, BrokerTradeResult, FixedClock, TradeRetcode
from traderia.mt5 import translate
from traderia.mt5.adapter import Mt5Broker
from traderia.mt5.command_checks import CommandVerifier
from traderia.mt5.dispatch import Command, Dispatcher
from traderia.mt5.fake_broker import FakeBroker, FakeSymbol, ForceRetcode, LoseResponse, PartialFill
from traderia.mt5.prepare import prepare_request
from traderia.mt5.reconcile import OutstandingBook, ReconcileQuery, ReconcileStatus, reconcile
from traderia.runtime.broker import BrokerFactsReader
from traderia.storage.audit import AuditLog
from traderia.storage.db.records import ContractStore
from traderia.storage.db.roles import UI_ROLE
from traderia.storage.db.streams import PgChainedStream
from traderia.strategies import AcceptanceOrders, AcceptancePlan

pytestmark = pytest.mark.integration

D = Decimal
M1 = timedelta(minutes=1)
AUDIT_STREAM = "services.audit"
LOOPBACK = "http://127.0.0.1:8765"
MAGIC = 101  # celui du banc (``tests/control_path_support``)
IOC_ONLY = 2  # drapeaux de remplissage du symbole : IOC seul, pour qu'un partiel soit possible (FOK le refuse entier)
REJECTED_RETCODE = int(TradeRetcode.REJECT)
STEP = D("0.001")  # pas de volume du symbole fictif
FAVOURABLE = D("0.00050")  # mouvement favorable avant chaque sortie
SWING = D("0.00030")  # 30 points de part et d'autre de l'ouverture de chaque barre

type Calendar = str  # "ok", "absent" ou "stale"


# --- dorsales : PostgreSQL pour la recette, interchangeables pour une mise au point hors base ------------------------


@dataclass(frozen=True, slots=True)
class Backends:
    """Où vont l'intention, la commande et l'audit. La recette utilise PostgreSQL (``pg_backends``)."""

    record_intent: Callable[[TradeIntent], object]
    issuer: Callable[[HmacKeyRing], CommandIssuer]
    audit: AuditLog
    stored_command: Callable[[UUID], OrderCommand | None]


def pg_backends(base: PgTestDatabase, clock: FixedClock) -> Backends:
    audit = AuditLog(PgChainedStream(base.as_role("tia_control"), "audit_events", AUDIT_STREAM), clock, actor="control")
    control = ContractStore(base.as_role("tia_control"))

    def issuer(ring: HmacKeyRing) -> CommandIssuer:
        binding = AccountBinding(
            account_ref=R, mode=TradingMode.DEMO, expected_login=LOGIN, expected_server=SERVER, magic=MAGIC
        )
        return CommandIssuer(
            base.as_role("tia_control"), audit=audit, keyring=ring, binding=binding, settings=CommandSettings()
        )

    return Backends(
        record_intent=ContractStore(base.as_role("tia_strategy")).put,
        issuer=issuer,
        audit=audit,
        stored_command=lambda command_id: control.get(OrderCommand, command_id=command_id),
    )


# --- le banc de la recette -------------------------------------------------------------------------------------------


def eurusd_ioc() -> FakeSymbol:
    """Paire fictive du banc en IOC seul, minimum 0,01 lot, pas de 0,001 lot. Un ordre de recette a pour volume le
    minimum du symbole (règle T1, ``size_acceptance``) : seul un pas plus fin que ce minimum permet un partiel (constat
    C10). Symbole fictif : rien n'y est une valeur XM."""
    return fx_symbol(
        name=EURUSD,
        commission_per_lot=COMMISSION,
        filling_flags_raw=IOC_ONLY,
        volume_step=STEP,
    )


class Recette(RecettePath):
    """Le banc de recette du chantier 1, avec : le lecteur du runtime pour le courtier, l'émetteur sur PostgreSQL, une
    clé HMAC générée en mémoire et un calendrier réglable. Les autres ports restent ceux du banc (constat C2)."""

    def __init__(self, make_backends: Callable[[FixedClock], Backends]) -> None:
        mandate = path_mandate(
            account_refs=(R,),
            allowed_approaches=(Approach.ACCEPTANCE_TEST,),
            allowed_asset_classes=(AssetClass.FX_MAJOR,),
            allowed_symbols=(EURUSD,),
        )
        super().__init__(PathSettings(mandate=mandate, account_ref=R))
        self.broker = FakeBroker(clock=self.clock, account=account(), symbols=(eurusd_ioc(),))
        self.broker.connect(LOGIN, SERVER, PASSWORD)
        self.backends = backends = make_backends(self.clock)  # l'audit suit l'horloge du banc
        self.ring = HmacKeyRing(HMAC_KEY_ID, {HMAC_KEY_ID: secrets.token_bytes(32)})  # jamais écrite
        self.calendar: Calendar = "ok"
        self.reader = BrokerFactsReader(
            account_ref=R,
            broker=self.broker,
            clock=self.clock,
            mode=TradingMode.DEMO,
            normalizer=self.normalizer,
            resolve_command=self.comments.get,
            guardian_magic=None,
            server_clock=self._server_clock,
            other_accounts=None,
        )
        self.outstanding = OutstandingBook(backends.audit)

    # --- étape 1 : le courtier par le runtime

    def broker_facts(self, account_ref: str, symbol: str | None, others: frozenset[str]) -> BrokerFacts:
        self.hook("broker_facts")
        return self.reader.broker_facts(account_ref, symbol, others)

    def _server_clock(self) -> ServerClockSample:
        """Fourni par le test : aucun producteur de l'horloge du serveur n'est encore assemblé (constat C2)."""
        now = self.clock.now()
        return ServerClockSample(
            account_ref=R, measured_at_utc=now, server_time_raw=int(now.timestamp()), offset_seconds=0
        )

    # --- calendrier réglable (constat C7)

    def control_facts(self, i: TradeIntent, symbols: frozenset[str]) -> ControlFacts:
        facts = super().control_facts(i, symbols)
        now = self.clock.now()
        if self.calendar == "absent":
            return replace(facts, calendar=None)
        if self.calendar == "stale":
            old = now - timedelta(days=30)
            return replace(facts, calendar=CalendarReading(captured_at=old, events=(event(captured_at=old),)))
        return facts

    # --- étape 5 : émission sur PostgreSQL, clé générée

    def sign(self, wanted: TradeIntent, judged: Judged) -> OrderCommand:
        command = self.backends.issuer(self.ring).issue(
            intent=wanted, risk=judged.risk, compliance=judged.compliance, now=self.clock.now()
        )
        self.entries[command.command_id] = command
        self.comments[command.comment] = command.command_id
        self.journal.add(command)
        return command

    def dispatcher(self, broker: BrokerPort | None = None) -> Dispatcher:
        port = broker or self.broker
        verifier = CommandVerifier(
            keyring=self.ring, expected=self.config, account_info=port.account_info, terminal_info=port.terminal_info
        )

        def prepare(command: Command) -> Callable[[], BrokerTradeResult]:
            request = prepare_request(command, self.readings(command, port), PREPARATION)
            self.requests.append(request)
            if isinstance(port, Mt5Broker):
                return port.prepare_send(request)
            return lambda: port.send(request)

        return Dispatcher(
            journal=self.journal,
            verify=verifier,
            prepare=prepare,
            entry_doubts=self.entry_doubts,
            stop_move_unknown=self.outstanding.stop_move_unknown,
            stop_state=lambda ref: KillSwitchState(level=KillSwitchLevel.NONE, since=OPENED),
            clock=self.clock,
            modifications=no_previous_modification(),
        )

    def _managing(self, held: Any, **over: Any) -> ManagementCommand:
        now = self.clock.now()
        base: dict[str, Any] = {
            "reason": ManagementReason.RISK_ENGINE,
            "account_ref": self.account_ref,
            "management_intent_id": None,
            "risk_decision_id": None,
            "compliance_decision_id": None,
            "created_at": now,
            "expires_at": now + timedelta(seconds=30),
            "expected_login": LOGIN,
            "expected_server": SERVER,
            "position_ticket": held and held.ticket,
            "position_side": held and held.side,
            "position_volume_lots": held and held.volume,
            "current_stop_loss": held and held.stop_loss,
            "close_volume_lots": None,
            "new_stop_loss": None,
        }
        if held:
            base["symbol"] = held.symbol
        command = self.ring.sign(management(**{**base, **over}))
        self.journal.add(command)
        return command


# --- la séance --------------------------------------------------------------------------------------------------------


def recette_plan() -> AcceptancePlan:
    return AcceptancePlan(
        version="1.0.0",
        symbol=EURUSD,
        timeframe="M1",
        start=START + 5 * M1,
        end=START + 80 * M1,
        every_bars=3,
        side_rule="ALTERNATE",
        lookback=3,
        stop_ranges=D(2),
        target_ranges=D(2),
    )


@dataclass
class Entry:
    intent: TradeIntent
    judged: Judged
    command: OrderCommand | None = None
    sent: CommandStatus | None = None


@dataclass
class Seance:
    """Ticks, barres et décisions minute par minute ; ``script`` dit ce que le courtier fera du prochain envoi."""

    path: Recette
    orders: AcceptanceOrders = field(default_factory=lambda: AcceptanceOrders(recette_plan(), SIM))
    entries: list[Entry] = field(default_factory=list)
    minute: int = 0
    price: Decimal = field(default_factory=lambda: D("1.10000"))
    _script: Callable[[OrderCommand], tuple[Any, ...]] | None = None

    def tick(self, at: datetime, bid: Decimal) -> None:
        self.path.clock.advance((at - self.path.clock.now()).total_seconds())
        self.path.broker.push_tick(EURUSD, bid, bid + D("0.00010"))

    def bars(self) -> tuple[Bar, ...]:
        broker = self.path.broker
        columns = broker.bars_range(EURUSD, "M1", 0, broker.server_time() + 60)
        return translate.bars(
            columns,
            symbol=EURUSD,
            timeframe="M1",
            source=broker,
            mode=TradingMode.DEMO,
            account_ref=R,
            normalizer=self.path.normalizer,
        )

    def step(self) -> list[Entry]:
        """Fin de la minute en cours (deux ticks à 30 points de part et d'autre de son ouverture, puis retour à
        l'ouverture), puis ouverture de la suivante et décision. Sans aléa ; l'amplitude laisse au stop du plan plus
        que la distance minimale du symbole, et la clôture reste au prix courant, pour les deux sens."""
        if self.minute:
            opened = START + self.minute * M1
            for seconds, swing in ((20, SWING), (40, -SWING), (50, D(0))):
                self.tick(opened + timedelta(seconds=seconds), self.price + swing)
        self.minute += 1
        self.price += D("0.00001")
        self.tick(START + self.minute * M1, self.price)
        return self.decide()

    def until_intent(self, script: Callable[[OrderCommand], tuple[Any, ...]] | None, limit: int = 12) -> Entry:
        """Avance jusqu'à la prochaine intention ; ``script`` règle l'envoi suivant au vu de la commande signée."""
        for _ in range(limit):
            made = self.decide_with(script)
            if made:
                return made[0]
        raise AssertionError("aucune intention du plan dans la fenêtre attendue")

    def decide_with(self, script: Callable[[OrderCommand], tuple[Any, ...]] | None) -> list[Entry]:
        self._script = script
        return self.step()

    def decide(self) -> list[Entry]:
        now = self.path.clock.now()
        made: list[Entry] = []
        for wanted in self.orders.on_bar(View(now, self.bars()), book_of(self.path)):
            self.path.backends.record_intent(wanted)  # étape 3 : l'auteur range son intention
            judged = self.path.judge(wanted)
            assert isinstance(judged, Judged), judged
            entry = Entry(intent=wanted, judged=judged)
            made.append(entry)
            self.entries.append(entry)
            if not _approved(judged):
                continue
            entry.command = self.path.sign(wanted, judged)
            if self._script is not None:
                self.path.broker.script_send(*self._script(entry.command))
            entry.sent = self.path.dispatcher().dispatch(entry.command)
        return made


def _approved(judged: Judged) -> bool:
    return (
        judged.risk.status is not RiskDecisionStatus.REJECTED and judged.compliance.status is ComplianceStatus.ALLOWED
    )


def _half_volume(command: OrderCommand) -> Decimal:
    half = (command.volume_lots / 2).quantize(STEP)
    assert STEP <= half < command.volume_lots, "le partiel demande un volume décidé d'au moins deux pas"
    return half


def _half(command: OrderCommand) -> tuple[Any, ...]:
    return (PartialFill(_half_volume(command)),)


def query_for(path: Recette, command: OrderCommand, *, since: int, before: frozenset[int]) -> ReconcileQuery:
    return ReconcileQuery(
        comment=command.comment,
        magic=MAGIC,
        symbol=command.symbol,
        volume=command.volume_lots,
        window_start=since,
        window_end=path.broker.server_time() + 60,
        order_type=BrokerOrderType.BUY if command.side.value == "BUY" else BrokerOrderType.SELL,
        stop_loss=command.stop_loss,
        tickets_before=before,
    )


def close_position(path: Recette) -> CommandStatus:
    """Sortie protectrice de la position du compte : commande de gestion signée et envoyée, sans les moteurs.

    Le prix va d'abord de 50 points dans le sens de la position, sans aléa : la sortie se fait en gain, au-delà de
    l'écart et de la commission. Sans cela, chaque aller-retour perd, et la pause après pertes consécutives du Risk
    Engine (``risk.ledger.loss_pause``) arrête la séance : la règle joue, elle n'est ni contournée ni affaiblie."""
    (held,) = path.broker.positions()
    tick = path.broker.last_tick(EURUSD)
    bid = tick.bid + FAVOURABLE if held.side is Side.BUY else tick.bid - FAVOURABLE
    path.clock.advance(5)
    path.broker.push_tick(EURUSD, bid, bid + (tick.ask - tick.bid))
    duty = path.duty(held.ticket)
    duty, advice = path.exit_step(duty)
    assert advice.step is ExitStep.ISSUE
    (issued,) = duty.commands
    status = path.journal.status(issued.command_id)
    assert status is not None
    return status


def tickets(path: Recette) -> frozenset[int]:
    return frozenset(
        {o.ticket for o in path.broker.open_orders()}
        | {p.ticket for p in path.broker.positions()}
        | {o.ticket for o in path.broker.history_orders(0, 2**33)}
    )


@dataclass
class Outcome:
    rejected: Entry
    partial: Entry
    partial_held: Decimal
    partial_exit: CommandStatus
    filled: Entry
    filled_exit: CommandStatus
    lost: Entry
    lost_found: ReconcileStatus
    lost_settled: CommandStatus
    lost_partial: Entry
    lost_partial_found: ReconcileStatus
    lost_partial_filled: Decimal
    lost_partial_settled: CommandStatus
    calendar_absent: Entry
    calendar_stale: Entry
    exit_without_calendar: CommandStatus


def run_recette(make_backends: Callable[[FixedClock], Backends]) -> tuple[Recette, Outcome]:
    path = Recette(make_backends)
    seance = Seance(path)

    rejected = seance.until_intent(lambda c: (ForceRetcode(REJECTED_RETCODE, "refus"),))
    partial = seance.until_intent(_half)
    (partial_position,) = path.broker.positions()
    partial_exit = close_position(path)
    filled = seance.until_intent(lambda c: ())
    filled_exit = close_position(path)

    # Étape 8 : réponse perdue sur une exécution complète, puis réconciliation par l'historique.
    before, since = tickets(path), path.broker.server_time() - 1
    lost = seance.until_intent(lambda c: (LoseResponse(),))
    assert lost.command is not None
    query = query_for(path, lost.command, since=since, before=before)
    path.outstanding.open(lost.command.command_id, query, opened_at=path.clock.now(), stop_move_of=None)
    found = reconcile(path.broker, query)
    path.outstanding.record(lost.command.command_id, found)
    lost_settled = path.dispatcher().settle(lost.command, found.status)
    close_position(path)

    # AC1-23 : calendrier absent, puis périmé ; une sortie reste possible sans calendrier.
    path.calendar = "absent"
    calendar_absent = seance.until_intent(None)
    path.calendar = "stale"
    calendar_stale = seance.until_intent(None)
    path.calendar = "ok"
    held = seance.until_intent(lambda c: ())
    assert held.sent is CommandStatus.FILLED
    path.calendar = "absent"
    exit_without_calendar = close_position(path)
    path.calendar = "ok"

    # C9 (ADR 0045), en dernier : le partiel final retrouvé règle la commande, sur le résultat complet.
    before, since = tickets(path), path.broker.server_time() - 1
    lost_partial = seance.until_intent(lambda c: (*_half(c), LoseResponse()))
    assert lost_partial.command is not None
    query = query_for(path, lost_partial.command, since=since, before=before)
    path.outstanding.open(lost_partial.command.command_id, query, opened_at=path.clock.now(), stop_move_of=None)
    found_partial = reconcile(path.broker, query)
    path.outstanding.record(lost_partial.command.command_id, found_partial)
    lost_partial_settled = path.dispatcher().settle(lost_partial.command, found_partial)
    close_position(path)

    return path, Outcome(
        rejected=rejected,
        partial=partial,
        partial_held=partial_position.volume,
        partial_exit=partial_exit,
        filled=filled,
        filled_exit=filled_exit,
        lost=lost,
        lost_found=found.status,
        lost_settled=lost_settled,
        lost_partial=lost_partial,
        lost_partial_found=found_partial.status,
        lost_partial_filled=found_partial.filled_volume,
        lost_partial_settled=lost_partial_settled,
        calendar_absent=calendar_absent,
        calendar_stale=calendar_stale,
        exit_without_calendar=exit_without_calendar,
    )


# --- la recette -------------------------------------------------------------------------------------------------------


def _refused_by_calendar(entry: Entry) -> bool:
    risk = entry.judged.risk
    failed = {c.rule_id for c in risk.checks if not c.passed}
    return risk.status is RiskDecisionStatus.REJECTED and RULE_CALENDAR in failed


def check_recette(path: Recette, outcome: Outcome) -> int:
    """Étapes 1 à 9 ; rend le nombre d'événements d'audit, que l'étape 10 relit par l'API."""
    backends = path.backends
    # 2 à 7 : chaque issue vient d'une intention du plan, jugée par les deux moteurs, émise et envoyée.
    assert outcome.rejected.sent is CommandStatus.REJECTED
    assert outcome.partial.sent is CommandStatus.PARTIALLY_FILLED
    assert outcome.filled.sent is CommandStatus.FILLED
    assert outcome.partial_exit is CommandStatus.FILLED and outcome.filled_exit is CommandStatus.FILLED
    for entry in (outcome.rejected, outcome.partial, outcome.filled, outcome.lost, outcome.lost_partial):
        assert entry.command is not None
        assert entry.command.intent_id == entry.intent.intent_id
        assert (entry.command.risk_decision_id, entry.command.compliance_decision_id) == (
            entry.judged.risk.decision_id,
            entry.judged.compliance.decision_id,
        )
        path.ring.verify(entry.command)
        assert backends.stored_command(entry.command.command_id) == entry.command  # étape 5 sur PostgreSQL

    # 7 : le reliquat du partiel est annulé par le courtier (IOC) ; seul le volume exécuté est tenu.
    partial = outcome.partial.command
    assert partial is not None
    partial_request = next(r for r in path.requests if r.comment == partial.comment)
    assert partial_request.volume == partial.volume_lots
    assert outcome.partial_held == _half_volume(partial) < partial.volume_lots

    # 8 : la réponse perdue se retrouve dans l'historique et la commande passe à FILLED.
    assert outcome.lost.sent is CommandStatus.UNKNOWN
    assert outcome.lost_found is ReconcileStatus.FILLED
    assert outcome.lost_settled is CommandStatus.FILLED
    assert not path.outstanding.blocking

    # C9 (ADR 0045) : le partiel est retrouvé, avec son volume exécuté, reliquat clos ; la commande passe de UNKNOWN
    # à PARTIALLY_FILLED et ne retient plus aucune entrée.
    lost_partial = outcome.lost_partial.command
    assert lost_partial is not None
    assert outcome.lost_partial.sent is CommandStatus.UNKNOWN
    assert outcome.lost_partial_found is ReconcileStatus.PARTIALLY_FILLED
    assert D(0) < outcome.lost_partial_filled < lost_partial.volume_lots
    assert outcome.lost_partial_settled is CommandStatus.PARTIALLY_FILLED
    assert not path.outstanding.blocking

    # AC1-23 : entrées refusées sans calendrier valide, jamais signées ; la sortie passe.
    for entry in (outcome.calendar_absent, outcome.calendar_stale):
        assert _refused_by_calendar(entry), entry.judged.risk.checks
        assert entry.command is None
    assert outcome.exit_without_calendar is CommandStatus.FILLED

    # 9 : audit chaîné sur PostgreSQL ; seules les réconciliations y sont (constat C5 : émission non auditée).
    events = [(e.action, e.subject_id) for e in backends.audit.events()]
    for command in (outcome.lost.command, lost_partial):
        assert command is not None
        subject = str(command.command_id)
        assert ("order.outcome.unknown", subject) in events
        assert ("order.reconciled", subject) in events
    reconciled = [e.payload for e in backends.audit.events() if e.action == "order.reconciled"]
    assert [p["status"] for p in reconciled] == ["FILLED", "PARTIALLY_FILLED"]

    # Rien de réel : tout reste simulé.
    assert path.broker.data_origin.value == "SIMULATED"
    return len(events)


def test_the_vertical_recette_on_the_fake_broker(pg_db: PgTestDatabase) -> None:
    with pg_db.child() as base:
        path, outcome = run_recette(lambda clock: pg_backends(base, clock))
        recorded = check_recette(path, outcome)

        # 10 : lecture par l'API locale, rôle de l'interface : la chaîne d'audit est entière et vérifiée.
        assembler = Assembler(
            api_read.PgReadRepository(base.as_role(UI_ROLE)),
            FixedClock(path.clock.now()),
            lambda: DeclaredAccounts(Availability.NOT_DEPLOYED),
        )
        with TestClient(create_app(assembler), base_url=LOOPBACK) as client:
            response = client.get(f"{API_PREFIX}/integrity")
        assert response.status_code == 200
        chains = [c for c in response.json()["chains"] if c["table"] == "audit_events" and c["stream"] == AUDIT_STREAM]
        assert len(chains) == 1
        assert chains[0]["state"] == ChainState.VERIFIED.value
        assert chains[0]["records"] == recorded
