"""L'assemblage du service XM en développement : chaque pièce est branchée ici, et rien ne se décide (ADR 0058).

Le compte n'est jamais lu ni servi par un autre objet que ``XmGround`` : le faux courtier, et ses lectures vérifiées.

- **Deux jeux de ports, jamais une connexion.** ``ControlSide`` et ``ExecutionSide`` sont ouverts ailleurs, chacun sous
  son rôle. Aucune fonction ne reçoit les deux connexions (ADR 0058, § 2).
- **Aucune pièce n'est facultative.** Une pièce que d'autres préparent est dans ``Awaited`` : l'appelant la donne.
  L'oublier est une erreur de construction, jamais un silence.
- **Une seule horloge sans recul**, un seul ``QuotaPatience``, un seul ``OpeningWait`` et un seul jeu de contrôles
  d'entrée, donnés à toutes les pièces.
- **Deux blocs ``brief`` ne s'emboîtent pas** : un bloc entoure la lecture d'un prix (``GuardedPrices``), d'autres la
  photographie, l'origine d'une position, la liste des ordres, chaque lecture d'une fermeture avant sa signature, les
  numéros manquants et la relecture des réponses. Ils se suivent. Un bloc oublié ferait dormir la boucle, donc les
  fermetures, jusqu'à une minute. ``SendQuota.within`` en ouvre un autour de la vérification du compte, et un autre
  autour de toute la préparation d'un envoi. Ce dernier et celui des faits d'une entrée (``_facts_block``)
  contiennent la lecture d'un prix : il s'y lit donc sans le sien (``_price_block``).
- **Deux blocs de la réserve des lectures non plus** (ADR 0024) : celui d'une sortie due se ferme à la signature, celui
  de la commande signée s'ouvre à l'envoi, et celui des faits d'une entrée ne s'ouvre dans aucun des deux.
- **Le courtier donné au répartiteur est nu** ; les lectures de l'émetteur des sorties passent par
  ``XmFailures.watched``. Une liaison perdue interrompt alors le passage au lieu de compter comme un refus.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from typing import Final, Protocol
from uuid import UUID

from sqlalchemy import Connection

from traderia.control.exit_book import ExitDutyStore
from traderia.control.exit_issuance import CitingIssuer, ExitIssuer
from traderia.control.exits import CommandReading, ReadCommand
from traderia.control.keys import HmacKeyRing
from traderia.control.kill_switch import KillSwitch, TextsNotKept
from traderia.control.position_identity import PositionNumbers
from traderia.control.position_origin import SignedEntry
from traderia.control.proof_schedule import ProofSchedule
from traderia.control.risk.rules import RiskSettings, weekend_close_due
from traderia.control.risk.worst_price import check_entry_order_type
from traderia.control_service.base_outage import BaseOutage
from traderia.control_service.damaged_closes import DamagedCloses
from traderia.control_service.emergency_exits import EmergencyExits
from traderia.control_service.exit_alerts import ExitAlerts
from traderia.control_service.exit_recovery import ExitRecovery, RecoveryPhase
from traderia.control_service.mandate_exits import MandateExits
from traderia.control_service.position_ceiling import PositionCeiling
from traderia.control_service.stop_exits import StopExits
from traderia.control_service.unproven_outcomes import NUMBERLESS_HELD, NUMBERLESS_OVER, UnprovenOutcomes
from traderia.control_service.xm_loop import XmAccountLoop, XmLoopSettings, XmState
from traderia.control_service.xm_pulse import XmPulse
from traderia.core.contracts import (
    HoldingRules,
    KillSwitchCommand,
    ManagementCommand,
    OrderCommand,
    SymbolSpec,
    TradingMode,
)
from traderia.core.contracts.enums import CommandStatus, KillSwitchLevel, KillSwitchOrigin, ManagementAction
from traderia.core.ports import BrokerOrder, BrokerPosition, BrokerSymbolInfo, BrokerTradeResult, Clock
from traderia.mt5 import translate
from traderia.mt5.account_reads import AccountReads
from traderia.mt5.command_checks import CommandVerifier
from traderia.mt5.dispatch import Command, Dispatcher
from traderia.mt5.entry_start import EntryStart
from traderia.mt5.exit_reads import READS_LEFT_AT_SIGNING, ExitReads, Places, seconds_before_preparing
from traderia.mt5.gateway import AccountGateway, AccountJournal
from traderia.mt5.lost_closes import LostCloses, LostText
from traderia.mt5.missing_numbers import MissingNumbers, NumberStore
from traderia.mt5.modifications import Modifications
from traderia.mt5.outcome_reports import EntryJournal, OutcomeReports
from traderia.mt5.position_numbers import RecordedNumbers
from traderia.mt5.prepare import PreparationLimits, PreparationRefusedError, Readings, prepare_request
from traderia.mt5.quota_patience import QuotaPatience
from traderia.mt5.reconcile import OutstandingBook
from traderia.mt5.timestamps import TimestampNormalizer
from traderia.mt5.undated_prices import PriceReader, PriceSource, ReadPrice
from traderia.mt5.xm_settling import WithoutText, XmOutcomes, XmQueries
from traderia.storage.db.budget import LeaseError
from traderia.storage.db.command_journal import CommandJournalError, nothing_was_written
from traderia.storage.db.records import DamagedClose, RecordIntegrityError
from traderia.storage.db.signed_entries import SignedEntryRecord

from .command_journal import CommandOutcomeReader
from .control_facts import LastSignedMandates
from .exit_sending import BookNoter, SignedExitSender
from .exit_turns import DueReads, ExitTurns
from .held_positions import HeldPositions
from .opening_wait import OpeningWait
from .simulated_stores import CommandBase
from .spaced_origins import SpacedOrigins
from .xm_checks import EntryCheck, EntryChecks
from .xm_connection import DevelopmentSession, XmConnection
from .xm_damaged import DamageWatch
from .xm_entries import EntryRecords
from .xm_exits import GATEWAY_READ, ExitParts, OrderCancelling, XmExits
from .xm_failures import XmFailures
from .xm_lease import LeaseInHand
from .xm_mandate import XmLastMandate
from .xm_prices import GuardedPrices, XmPrices
from .xm_proven import refuse_unproven_claims
from .xm_quota import Limiter, SendQuota
from .xm_reading import AccountReader
from .xm_scope import XmGround
from .xm_sending import BrokerAnswers, XmSend
from .xm_snapshots import SnapshotStore, XmSnapshots
from .xm_steps import Intents, Lease, Outcomes, XmAccountSteps, XmStepParts
from .xm_watched_account import WatchedAccount

_CLOSES: Final = frozenset({ManagementAction.CLOSE, ManagementAction.PARTIAL_CLOSE})
_BASE_LOST_TOO_LONG: Final = "BASE_LOST_TOO_LONG"


# --- ce que l'appelant donne


class StopCopy(Protocol):
    """``KillSwitchCopy``, sous ``tia_control``, avec les limites de durée du service."""

    def copy(self) -> tuple[str, ...]: ...

    def confirmed(self, account_ref: str) -> KillSwitchCommand | None: ...


class AlertsPath(Protocol):
    """``XmAlerts``, dont le fil de lecture est lancé par le service."""

    def doubts(self) -> tuple[str, ...]: ...


class HeldLease(Lease, Protocol):
    """``ConnectorLease``."""

    def token(self) -> int: ...

    def excluded(self) -> bool: ...


class ServiceJournal(AccountJournal, EntryJournal, NumberStore, Protocol):
    """``PgCommandJournal`` : une seule pièce, sous le bail."""

    def start_entry(self, command_id: UUID, reason: str, numbers_before: frozenset[int]) -> None: ...

    def numbers_before(self, command_ids: Iterable[UUID]) -> Mapping[UUID, frozenset[int] | None]: ...

    def last_stop_move(self, account_ref: str, position_ticket: int, excluding: UUID) -> datetime | None: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class ControlSide:
    """Ce que ``tia_control`` lit et écrit. ``issuer`` : ``ExitIssuer`` avec tout sauf le carnet et la lecture des
    issues, que l'assemblage lui donne. ``damaged_closes`` et ``lost_closes`` : les fermetures abîmées du compte, et ce
    que la base dit encore de l'une d'elles. Sans elles, une fermeture abîmée ne se trouverait qu'en fermant une
    position, et son issue resterait inconnue : aucune des deux n'est facultative."""

    exits: ExitDutyStore
    mandates: LastSignedMandates
    signed: Callable[[str], tuple[SignedEntryRecord, ...]]
    origins: Callable[[str], Sequence[SignedEntry]]
    states: CommandBase
    command: Callable[[UUID], Command | None]
    issuer: Callable[[BookNoter, ReadCommand], ExitIssuer]
    outstanding: OutstandingBook
    stop_copy: StopCopy
    damaged_closes: Callable[[str], tuple[DamagedClose, ...]]
    lost_closes: Callable[[UUID], LostText | None]


@dataclass(frozen=True, slots=True, kw_only=True)
class ExecutionSide:
    """Ce que ``tia_exec`` lit et écrit."""

    lease: HeldLease
    journal: ServiceJournal
    recorded: RecordedNumbers
    snapshots: SnapshotStore


@dataclass(frozen=True, slots=True, kw_only=True)
class XmRules:
    """Lues dans les fichiers versionnés, sans valeur par défaut. ``guardian_qualified`` et ``close_by_ticket_proven``
    disent ce qui est prouvé, pas ce qui est voulu : sur un compte XM, ils restent faux tant que la recette ne l'a pas
    montré."""

    magic: int
    preparation: PreparationLimits
    loop: XmLoopSettings
    risk: RiskSettings
    stop_move_interval: timedelta | None
    guardian_qualified: bool
    close_by_ticket_proven: bool


class ReadingLimiter(Limiter, Places, Protocol):
    """``RateLimiter`` : l'attente d'un envoi, et les places de lecture de la minute."""


@dataclass(frozen=True, slots=True, kw_only=True)
class World:
    clock: Clock
    monotonic: Callable[[], float]
    limiter: ReadingLimiter  # le limiteur de débit du terminal
    patience: QuotaPatience  # celle que ce limiteur emploie : une autre ne limiterait rien
    exit_reads: ExitReads  # la réserve des lectures de ce limiteur (ADR 0024) ; courtier factice : ``NothingCounted``


@dataclass(frozen=True, slots=True, kw_only=True)
class Awaited:
    """Les pièces que cet assemblage ne construit pas encore. Chacune vient d'une décision ou d'une branche à part.

    - ``cancels`` : annuler nos ordres en attente (question 5 du propriétaire) ;
    - ``register`` : transactions écrites, puis registre à jour ;
    - ``market``, ``server_offset``, ``normalizer`` : l'heure du serveur, par compte (ADR 0055). ``market`` reçoit la
      seule source des prix. Il en lit un à chaque passage : sur un compte calme, personne d'autre ne le fait, et sans
      prix la photographie du compte ne s'écrit jamais. ``server_offset`` sert aussi base coupée : il ne lit pas la
      base et ne lève rien, il rend ``None`` si l'écart n'est pas connu ;
    - ``market_closed`` : vrai seulement si ce symbole est fermé **à coup sûr** ; ``markets_closed`` : tous le sont ;
    - ``weekend_ahead`` : une raison de plus de tenir les fermetures du week-end pour dues. L'assemblage les juge déjà
      lui-même, avec les réglages des fermetures ;
    - ``guardian_read_since`` : le gardien a lu un signe écrit à partir de cette heure ;
    - ``checks`` : les contrôles d'entrée que rien n'est ici capable de dire ;
    - ``beat`` : le battement par compte, en base ;
    - ``intents`` : la file, son jugement et son envoi ; son juge emploie ``EntryWay.risk``."""

    cancels: OrderCancelling
    register: Callable[[], bool]
    market: Callable[[PriceSource], Callable[[], bool]]
    integrity: Callable[[], bool]
    normalizer: TimestampNormalizer
    server_offset: Callable[[], int | None]
    market_closed: Callable[[str], bool]
    markets_closed: Callable[[], bool]
    weekend_ahead: Callable[[], bool]
    guardian_read_since: Callable[[datetime], bool]
    checks: Mapping[EntryCheck, Callable[[], tuple[str, ...]]]
    beat: Callable[[XmState], bool]
    intents: Callable[[EntryWay], JudgedIntents]


class JudgedIntents(Intents, Protocol):
    """La file des intentions, qui dit avec quels réglages du risque elle les juge : ceux que rend son juge
    (``EntryJudge.risk_settings``), jamais une copie de ``EntryWay.risk``, qui se vérifierait elle-même."""

    @property
    def risk_settings(self) -> RiskSettings: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class EntryWay:
    """Ce qu'une entrée emploie du service : l'envoi, seul chemin vers le courtier, la passerelle qui la retient, et les
    réglages du risque des fermetures. ``JudgeSettings.risk`` les reçoit d'ici, jamais d'ailleurs.

    Pour les faits du jugement (``XmFacts``) : ``reads`` et ``prices`` sont ceux de la boucle, ``held`` les symboles des
    positions et des ordres de sa dernière lecture, ``brief`` un bloc bref où un prix se lit sans le sien, et
    ``normalizer`` l'heure du compte. ``spec`` traduit des caractéristiques déjà lues, avec l'heure de leur lecture : il
    n'interroge pas le terminal. ``failures`` dit quelle erreur dépasse une seule intention."""

    send: Callable[[Command], CommandStatus | None]
    paused: Callable[[str], bool]  # prix en pause : aucune entrée sur ce symbole
    risk: RiskSettings
    spec: Callable[[BrokerSymbolInfo, datetime], SymbolSpec]
    reads: AccountReads
    prices: GuardedPrices
    held: Callable[[], frozenset[str]]
    brief: Callable[[], AbstractContextManager[None]]
    normalizer: TimestampNormalizer
    failures: XmFailures


# --- petites pièces de branchement


def _refuse_unbounded(command: Command, spec: SymbolSpec | None) -> None:
    """Le mode a pu changer depuis le jugement : la même règle, sur les caractéristiques qui servent à écrire cet ordre
    (ADR 0050). Une fermeture, une annulation ou un stop déplacé n'est jamais retenu ici."""
    if not isinstance(command, OrderCommand) or spec is None:  # sans caractéristiques, ``prepare_request`` refuse
        return
    check = check_entry_order_type(order_type=command.order_type, execution_mode=spec.execution_mode)
    if not check.passed:
        raise PreparationRefusedError("PRICE_NOT_BOUNDED", check.rule_id)


class _WatchedOutcomes:
    """``CommandOutcomeReader``, dont une erreur qui interrompt la boucle remonte sous le nom qu'elle attend. Il garde
    la lecture groupée : la signature d'une fermeture en dépend (``ExitIssuer``)."""

    def __init__(self, reader: CommandOutcomeReader, failures: XmFailures) -> None:
        self._one, self._many = failures.watched(reader), failures.watched(reader.many)

    def __call__(self, command_id: UUID) -> CommandReading | None:
        return self._one(command_id)

    def many(
        self, command_ids: Iterable[UUID], *, connection: Connection | None = None
    ) -> Mapping[UUID, CommandReading]:
        return self._many(command_ids, connection=connection)


class _WatchedTargets:
    """Les lectures de l'émetteur des sorties. Un terminal perdu y interrompt le passage."""

    def __init__(self, account: WatchedAccount, failures: XmFailures) -> None:
        self.positions = failures.watched(account.positions)
        self.open_orders = failures.watched(account.open_orders)


class _WatchingSteps(XmAccountSteps):
    """À la fin de **chaque** passage, même sans base ni terminal : les surveillances qui comptent une durée. L'une en
    échec n'empêche pas les autres ; la dernière erreur remonte, et la boucle verrouille les entrées. De deux échecs, le
    type du premier ne se dit pas."""

    def __init__(
        self,
        parts: XmStepParts,
        *,
        account_ref: str,
        account: WatchedAccount,
        damaged: DamagedCloses,
        alerts: Callable[[], object],
    ) -> None:
        super().__init__(parts, account_ref=account_ref)
        self._account = account
        self._damaged = damaged
        self._alerts = alerts

    def watch_exits(self, *, decided: bool) -> None:
        try:
            super().watch_exits(decided=decided)
        finally:
            try:
                self._damaged.remind()  # ne lit rien
            finally:
                try:
                    self._alerts()  # ne lit ni le terminal ni le disque
                finally:
                    self._account.watch()  # la même réponse du terminal que la première : rien ne l'a interrogé depuis


@dataclass(frozen=True, slots=True, kw_only=True)
class AssembledXm:
    """Ce que le service fait marcher : une boucle, et le signe de vie qui la regarde."""

    loop: XmAccountLoop
    pulse: XmPulse


# --- l'assemblage


class _Assembly:
    def __init__(
        self,
        ground: XmGround,
        *,
        session: DevelopmentSession,
        connection: XmConnection,
        control: ControlSide,
        execution: ExecutionSide,
        keyring: HmacKeyRing,
        kill_switch: KillSwitch,
        alerts: AlertsPath,
        rules: XmRules,
        world: World,
        awaited: Awaited,
    ) -> None:
        refuse_unproven_claims(
            ground.broker,
            guardian_qualified=rules.guardian_qualified,
            close_by_ticket_proven=rules.close_by_ticket_proven,
        )
        self.ref = ground.scope.account_ref
        self.ground, self.reads, self.session, self.connection = ground, ground.reads, session, connection
        self.control, self.execution, self.keyring = control, execution, keyring
        self.kill_switch, self.alerts, self.rules, self.awaited = kill_switch, alerts, rules, awaited
        awaited.normalizer.require_source(self.reads)  # ``HeldPositions`` convertit sans connaître la source
        self.clock, self.monotonic = world.clock, world.monotonic
        self.brief: Callable[[], AbstractContextManager[None]] = world.patience.brief
        self.limiter = world.limiter
        self.quota = SendQuota(world.limiter, world.patience, monotonic=world.monotonic)
        self.price_inside = False  # un bloc bref est ouvert, et un prix s'y lit
        self.exit_reads, self.turns = world.exit_reads, ExitTurns()
        self.due_reads = DueReads(
            world.exit_reads,
            places=world.limiter,
            send=self.quota.room,
            turns=self.turns,
            seen=self._numbers_seen,
            untried=self._untried,
        )
        self.damaged: Callable[[], frozenset[UUID]] = frozenset  # celles que l'émetteur a trouvées abîmées en base
        self.unsearched: Callable[[], tuple[str, ...]] = tuple  # un doute, tant qu'elles n'ont pas été cherchées
        self.failures = XmFailures(account_ref=self.ref, lease_taken=execution.lease.excluded)
        self.lease = LeaseInHand(
            execution.lease, account_ref=self.ref, failures=self.failures, monotonic=self.monotonic
        )
        self.account = WatchedAccount(session, monotonic=self.monotonic)
        self.guarded = GuardedPrices(
            self.reads, account_ref=self.ref, brief=self._price_block, monotonic=self.monotonic
        )
        self.prices = XmPrices(
            PriceReader(
                self.guarded,
                account_ref=self.ref,
                mode=TradingMode.DEMO,
                normalizer=awaited.normalizer,
                monotonic=self.monotonic,
                max_age_seconds=rules.preparation.quote_max_age_seconds,
            ),
            account_ref=self.ref,
            market_closed=awaited.market_closed,
            monotonic=self.monotonic,
        )
        self.origins = SpacedOrigins(
            self.reads, self._positions, control.origins, schedule=ProofSchedule(self.monotonic), brief=self.brief
        )
        self.recovery = ExitRecovery(control.exits, self.clock, accounts=frozenset({self.ref}), origins=self.origins)
        self.exit_alerts = ExitAlerts(
            self.ref,
            unconfirmed=lambda: self.recovery.unconfirmed(self.ref),
            clock=self.clock,
            monotonic=self.monotonic,
        )
        self.outcomes_read = CommandOutcomeReader(
            control.states, clock=self.clock, sweep_period=rules.loop.sweep_period
        )
        self.emergency = EmergencyExits(
            self.recovery,
            account_ref=self.ref,
            stops=kill_switch,
            copied=self._copied,
            close_by_ticket_proven=rules.close_by_ticket_proven,
            monotonic=self.monotonic,
        )
        self.mandate = XmLastMandate(
            control.mandates, account_ref=self.ref, clock=self.clock, failures=self.failures, monotonic=self.monotonic
        )
        self.ceiling = PositionCeiling(self.ref, ceiling=rules.risk.max_account_positions, monotonic=self.monotonic)

    # --- lectures

    def _positions(self) -> tuple[BrokerPosition, ...]:
        """Celles de ce passage. Les sorties se construisent après l'origine des positions, qui les lit par ici."""
        return self.exits.positions()

    def _seen(self) -> tuple[BrokerPosition, ...] | None:
        reading = self.exits.reading
        return None if reading is None else reading.positions

    def _held_symbols(self) -> frozenset[str]:
        """Rien n'est encore lu : aucun. La passe des faits lit elle-même les positions et les ordres, et ajoute ceux
        qu'elle y trouve."""
        reading = self.exits.reading
        if reading is None:
            return frozenset()
        held: tuple[BrokerPosition | BrokerOrder, ...] = (*reading.positions, *reading.orders)
        return frozenset(one.symbol for one in held)

    def _numbers_seen(self) -> frozenset[PositionNumbers] | None:
        reading = self.exits.reading
        return None if reading is None else reading.numbers

    def _room_to_sign(self) -> bool:
        """La place de l'envoi, redemandée juste avant de signer."""
        return self.quota.room(seconds_before_preparing(self.limiter, READS_LEFT_AT_SIGNING))

    def _untried(self) -> int:
        return self.exits.untried()

    def _spec(self, symbol: str) -> SymbolSpec:
        return self._translated(self.reads.symbol_info(symbol), self.clock.now())

    def _translated(self, info: BrokerSymbolInfo, at: datetime) -> SymbolSpec:
        return translate.symbol_spec(
            info,
            source=self.reads,
            mode=TradingMode.DEMO,
            account_ref=self.ref,
            server=self.session.account.server,
            captured_at=at,
        )

    def _copied(self, account_ref: str) -> KillSwitchCommand | None:
        """La copie de l'arrêt d'urgence en base, relue même si son écriture vient d'échouer."""
        self.control.stop_copy.copy()
        return self.control.stop_copy.confirmed(account_ref)

    def _reread(self) -> None:
        """Pour la passerelle, qui garde l'erreur pour elle : sans ``noting``, une panne du terminal passerait pour
        celle de la base, et 15 minutes plus tard tout se fermerait."""
        self.failures.noting(GATEWAY_READ, self.reads.positions)

    # --- envoi

    def _readings(self, command: Command) -> Readings:
        """Juste avant d'envoyer : **le compte, puis les positions**. L'une des deux en échec, rien ne part. Une
        fermeture ne lit pas la liste des ordres : ``None`` veut dire « non lus », jamais « aucun ordre »."""
        at, info = self.clock.now(), self.reads.account_info()
        positions = self.reads.positions()
        action = command.action if isinstance(command, ManagementCommand) else None
        cancels = action is ManagementAction.CANCEL_PENDING  # ni prix, ni caractéristiques : rien ne la retient
        price = ReadPrice() if cancels else self.prices.read(command.symbol)
        return Readings(
            now=self.clock.now(),
            read_at=at,
            account_ref=self.ref,
            login=info.login,
            server=info.server,
            data_origin=self.reads.data_origin,
            spec=None if cancels else self._spec(command.symbol),
            tick=price.tick,
            undated=price.undated,
            positions=positions,
            orders=None if action in _CLOSES else self.reads.open_orders(),
        )

    def _price_block(self) -> AbstractContextManager[None]:
        """Un bloc bref déjà ouvert contient le prix : il ne s'en ouvre pas un second."""
        return nullcontext() if self.price_inside else self.brief()

    @contextmanager
    def _with_prices(self) -> Iterator[None]:
        self.price_inside = True
        try:
            yield
        finally:
            self.price_inside = False

    @contextmanager
    def _facts_block(self) -> Iterator[None]:
        """Les faits d'une entrée, prix compris, dans un seul bloc bref."""
        with self.brief(), self._with_prices():
            yield

    def _prepare(self, command: Command) -> Callable[[], BrokerTradeResult]:
        """Appelée par ``SendQuota.within`` seulement."""
        with self._with_prices():
            readings = self._readings(command)
        _refuse_unbounded(command, readings.spec)
        request = prepare_request(command, readings, self.rules.preparation, close_at_last_price=True)
        return partial(self.ground.broker.send, request)

    def _gateway(self) -> AccountGateway:
        journal = self.execution.journal
        return AccountGateway(
            journal,
            account_ref=self.ref,
            reread=self._reread,
            book_open=lambda ref: self.recovery.phase(ref) is RecoveryPhase.OPEN,
            entry_gate=self.checks,
            nothing_written=nothing_was_written,
            clock=self.clock,
            entries=journal,
            starts=journal,
        )

    def _dispatcher(self, gateway: AccountGateway, answers: BrokerAnswers) -> Dispatcher:
        note = f"signature vérifiée, clé {self.keyring.active_key_id}"
        return Dispatcher(
            journal=gateway,
            verify=answers.verifying(
                self.quota.within(
                    CommandVerifier(
                        keyring=self.keyring,
                        expected=self.session.account,
                        account_info=self.reads.account_info,
                        terminal_info=self.reads.terminal_info,
                    )
                )
            ),
            prepare=answers.prepare,
            entry_doubts=gateway.entry_doubts,
            stop_move_unknown=self.control.outstanding.stop_move_unknown,
            stop_state=self.kill_switch.state,
            clock=self.clock,
            modifications=Modifications(
                interval=self.rules.stop_move_interval, last_stop_move=self.execution.journal.last_stop_move
            ),
            exit_reads=self.exit_reads.signed,
            sending_note=lambda command: note,
            outcomes=self._reports(gateway),
            starts=EntryStart(self.reads, gateway, lease=self.execution.lease.token),
        )

    def _reports(self, gateway: AccountGateway) -> OutcomeReports:
        return OutcomeReports(gateway, clock=self.clock, data_origin=self.reads.data_origin)

    # --- sorties

    def _sender(self, send: XmSend) -> SignedExitSender:
        watched = self.failures.watched
        issuer = self.control.issuer(BookNoter(self.recovery), _WatchedOutcomes(self.outcomes_read, self.failures))
        self.issuer, self.damaged = issuer, lambda: issuer.damaged

        def under_the_stop() -> CitingIssuer | None:
            stop_id = self.emergency.citable()
            return None if stop_id is None else issuer.citing(stop_id)

        return SignedExitSender(
            account_ref=self.ref,
            recovery=self.recovery,
            broker=_WatchedTargets(self.account, self.failures),
            spec=watched(self._spec),
            issuer=issuer,
            send=send.close,
            read=watched(self.outcomes_read),
            clock=self.clock,
            alerts=self.exit_alerts,
            under_the_stop=under_the_stop,
            lease_ready=self.lease.ready,
            brief=self.brief,
            room=self._room_to_sign,
            due_reads=self.due_reads,
        )

    def _exits(self, send: XmSend) -> XmExits:
        awaited, rules = self.awaited, self.rules
        return XmExits(
            ExitParts(
                recovery=self.recovery,
                reader=AccountReader(
                    self.account,
                    account_ref=self.ref,
                    lease=self.execution.lease.token,
                    entries=EntryRecords(
                        self.ref,
                        signed=self.control.signed,
                        states=self.control.states.entries,
                        numbers_before=self.execution.journal.numbers_before,
                    ),
                    clock=self.clock,
                    monotonic=self.monotonic,
                    failures=self.failures,
                    brief=self.brief,
                ),
                sender=self._sender(send),
                cancels=awaited.cancels,
                emergency=self.emergency,
                stops=StopExits(self.recovery, account_ref=self.ref, magic=rules.magic, monotonic=self.monotonic),
                mandate=MandateExits(
                    self.recovery,
                    account_ref=self.ref,
                    magic=rules.magic,
                    mandate=self.mandate.current,
                    settings=rules.risk,
                    clock=self.clock,
                ),
                held=HeldPositions(awaited.normalizer, account_ref=self.ref).of,
                server_offset=awaited.server_offset,
                hedging=lambda: self.session.verified,  # ``check_account`` refuse tout autre mode de marge
                origins=self.origins,
                alerts=self.exit_alerts,
                opening=OpeningWait(awaited.market_closed),
                outage=BaseOutage(
                    self.ref,
                    lock=self._lock_everything,
                    guardian_qualified=rules.guardian_qualified,
                    market_closed=awaited.markets_closed,
                    weekend_ahead=self._weekend_ahead,
                    monotonic=self.monotonic,
                ),
                failures=self.failures,
                link_proven=lambda: self.account.link_proven,
                turns=self.turns,
            ),
            account_ref=self.ref,
            magic=rules.magic,
        )

    def _weekend_ahead(self) -> bool:
        """Les fermetures du week-end sont-elles dues ? Avec les réglages de ces fermetures, et le dernier mandat lu.
        Sans mandat connu, le week-end est tenu pour interdit : la coupure dure moins longtemps."""
        known = self.mandate.last_read()
        due = weekend_close_due(
            now=self.clock.now(),
            holding=HoldingRules() if known is None else known.holding,
            settings=self.rules.risk,
            server_offset_seconds=self.awaited.server_offset(),
        )
        return due or self.awaited.weekend_ahead()

    def _lock_everything(self) -> tuple[str, ...]:
        """La règle des longues coupures : l'arrêt « tout fermer » de ce compte. Ne se répète pas. Des textes non gardés
        ne comptent pas : l'arrêt est posé, et le propriétaire n'a rien à fermer."""
        missing = self.kill_switch.trigger(
            origin=KillSwitchOrigin.CONNECTOR,
            cause=_BASE_LOST_TOO_LONG,
            level=KillSwitchLevel.CLOSE_ALL_AND_LOCK,
            account_refs=(self.ref,),
        )
        return tuple(one for one in missing if not isinstance(one, TextsNotKept))

    # --- réponses attendues

    def _queries(self) -> XmQueries:
        return XmQueries(
            numbers_before=self.execution.journal.numbers_before,
            recorded=self.execution.recorded,
            server_offset=self.awaited.server_offset,
            clock_skew=timedelta(seconds=self.rules.preparation.clock_skew_seconds),
        )

    def _command(self, command_id: UUID) -> Command | None:
        """Un texte abîmé ne dit plus ce que la commande demandait : il vaut une commande absente de la base. L'issue
        d'une fermeture se cherche alors autrement (``WithoutText``). C'est un doute qui dure, pas une panne : les
        sorties des autres positions restent examinées. Une base qui ne répond pas, elle, remonte."""
        try:
            return self.control.command(command_id)
        except (RecordIntegrityError, ValueError):  # ``ValueError`` : le contrat refuse ce texte
            return None

    def _outcomes(self, dispatcher: Dispatcher, queries: XmQueries) -> XmOutcomes:
        journal = self.execution.journal
        return XmOutcomes(
            account_ref=self.ref,
            unsettled=journal.unsettled,
            status=journal.status,
            command=self._command,
            query=queries,
            settle=dispatcher.settle,
            broker=self.reads,
            outstanding=self.control.outstanding,
            schedule=ProofSchedule(self.monotonic),
            clock=self.clock,
            without_text=self._without_text(dispatcher),
        )

    def _without_text(self, dispatcher: Dispatcher) -> WithoutText:
        lost = LostCloses(
            self.ref,
            magic=self.rules.magic,
            told=self.control.lost_closes,
            noted=BookNoter(self.recovery).aimed_at,
            recorded=self.execution.recorded,
            server_offset=self.awaited.server_offset,
            clock=self.clock,
            clock_skew=timedelta(seconds=self.rules.preparation.clock_skew_seconds),
            monotonic=self.monotonic,
        )
        return WithoutText(lost=lost, settle=dispatcher.settle_without_text)

    def _watching_damage(self, outcomes: XmOutcomes, alerts: DamagedCloses) -> Outcomes:
        """Après la relecture des issues : une fermeture abîmée vient peut-être d'y trouver la sienne."""
        watch = DamageWatch(
            outcomes,
            read=partial(self.control.damaged_closes, self.ref),
            issuer=self.issuer,
            positions=self._seen,
            tell=alerts.positions_held,
            failures=self.failures,
            monotonic=self.monotonic,
        )
        self.unsearched = watch.doubts
        return watch

    def _numbers(self, gateway: AccountGateway, queries: XmQueries) -> MissingNumbers:
        return MissingNumbers(
            self.execution.journal,
            self.reads,
            query=queries,
            reports=self._reports(gateway),
            schedule=ProofSchedule(self.monotonic),
            brief=self.brief,
            unwritten=(CommandJournalError, LeaseError),
        )

    # --- entrées

    def _pulse_doubts(self) -> tuple[str, ...]:
        alive = self.pulse.alive_since
        unread = alive is None or not self.awaited.guardian_read_since(alive)
        return (*self.pulse.failures, *(("signe de vie pas encore lu par le gardien",) if unread else ()))

    def _snapshot_doubts(self) -> tuple[str, ...]:
        return self.snapshots.doubts()

    def _entry_checks(self) -> EntryChecks:
        """Les trois que l'assemblage sait dire, avec ceux des autres pièces. Un seul objet, relu avant de prendre une
        intention, puis juste avant l'envoi. ``EntryGate`` ne lit pas l'arrêt d'urgence : il se lit donc ici."""
        theirs = dict(self.awaited.checks)
        if EntryCheck.GATE in theirs:  # absent, ``EntryChecks`` le dit et refuse
            theirs[EntryCheck.GATE] = partial(self._gate_doubts, theirs[EntryCheck.GATE])
        if EntryCheck.MANDATE in theirs:
            theirs[EntryCheck.MANDATE] = partial(self._mandate_doubts, theirs[EntryCheck.MANDATE])
        ours: dict[EntryCheck, Callable[[], tuple[str, ...]]] = {
            EntryCheck.ALERT_PATH: self.alerts.doubts,
            EntryCheck.PULSE: self._pulse_doubts,
            EntryCheck.SNAPSHOT: self._snapshot_doubts,
        }
        return EntryChecks({**theirs, **ours}, account_ref=self.ref, failures=self.failures)

    def _read_mandate(self) -> bool:
        """Au démarrage, puis à chaque passage : un mandat relu se compare aussitôt au plafond du compte."""
        read = self.mandate.read()
        self.ceiling.judge(self.mandate.current())  # illisible, il n'y en a aucun : le plafond garde son dernier avis
        return read

    def _mandate_doubts(self, others: Callable[[], tuple[str, ...]]) -> tuple[str, ...]:
        return (*self.ceiling.doubts(), *others())

    def _gate_doubts(self, guardian: Callable[[], tuple[str, ...]]) -> tuple[str, ...]:
        """L'arrêt d'urgence, une fermeture signée abîmée en base, puis le gardien. Un arrêt inconnu vaut un arrêt posé,
        comme pour le répartiteur."""
        doubts = [*(["fermeture signée abîmée en base"] if self.damaged() else []), *self.unsearched()]
        state = self.kill_switch.state(self.ref)
        if state is None:
            doubts.insert(0, "arrêt d'urgence inconnu")
        elif state.level is not KillSwitchLevel.NONE:
            doubts.insert(0, f"arrêt d'urgence : {state.level.value}")
        return (*doubts, *guardian())

    def _intents(self, send: Callable[[Command], CommandStatus | None]) -> JudgedIntents:
        """Un seul objet pour les entrées, les fermetures et la durée d'une coupure. Deux réglages différents
        fermeraient les positions à une heure et laisseraient entrer jusqu'à une autre."""
        way = EntryWay(
            send=send,
            paused=self.guarded.paused,
            risk=self.rules.risk,
            spec=self._translated,
            reads=self.reads,
            prices=self.guarded,
            held=self._held_symbols,
            brief=self._facts_block,
            normalizer=self.awaited.normalizer,
            failures=self.failures,
        )
        intents = self.awaited.intents(way)
        if intents.risk_settings is not self.rules.risk:
            raise ValueError("réglages du risque : les entrées n'emploient pas ceux des fermetures")
        return intents

    # --- tout ensemble

    def _sending(self) -> None:
        """L'envoi se construit avant les sorties, qui le reçoivent : elles se cherchent au moment d'envoyer."""
        self.exits.sending()

    def _leaving(self, dispatch: Callable[[Command], CommandStatus], command: Command) -> CommandStatus:
        """Une sortie, déjà signée : le bail est prouvé de nouveau si la signature a duré. En échec, le journal juge.
        Une entrée ne bat jamais le bail."""
        if isinstance(command, ManagementCommand):
            self.lease.ready()
        return dispatch(command)

    def assemble(self) -> AssembledXm:
        rules, awaited, journal = self.rules, self.awaited, self.execution.journal
        self.checks = self._entry_checks()
        gateway = self._gateway()
        answers = BrokerAnswers(self.quota.within(self._prepare))
        dispatcher = self._dispatcher(gateway, answers)
        send = XmSend(
            partial(self._leaving, dispatcher.dispatch),
            account_ref=self.ref,
            held_here=answers.held_here,
            sending=self._sending,
            failures=self.failures,
        )
        self.exits = self._exits(send)
        self.snapshots = XmSnapshots(
            self.ground,
            store=self.execution.snapshots,
            lease=self.execution.lease.token,
            brief=self.brief,
            seen=self._seen,
            not_empty=self.exits.not_empty,
            newest_price_msc=lambda: self.guarded.newest_msc,
            markets_closed=awaited.markets_closed,
            normalizer=awaited.normalizer,
            clock=self.clock,
            monotonic=self.monotonic,
        )
        queries = self._queries()
        damaged = DamagedCloses(self.ref, damaged=self.damaged, monotonic=self.monotonic)
        steps = _WatchingSteps(
            XmStepParts(
                lease=self.lease,
                verify_account=self.connection.prove,
                gateway=gateway,
                sweep=lambda: journal.expire_overdue(self.ref, self.clock.now()),
                book=self.recovery.rebuild,
                mandate=self._read_mandate,
                exits=self.exits,
                numbers=self._numbers(gateway, queries),
                outcomes=self._watching_damage(self._outcomes(dispatcher, queries), damaged),
                brief=self.brief,
                register=awaited.register,
                market=awaited.market(self.guarded),
                integrity=awaited.integrity,
                checks=self.checks,
                intents=self._intents(send),
                unproven=UnprovenOutcomes(account_ref=self.ref, monotonic=self.monotonic),
                numberless=UnprovenOutcomes(
                    account_ref=self.ref, monotonic=self.monotonic, held=NUMBERLESS_HELD, over=NUMBERLESS_OVER
                ),
                snapshot=self.snapshots.write,
                beat=awaited.beat,
                states=self.control.states,
                failures=self.failures,
            ),
            account_ref=self.ref,
            account=self.account,
            damaged=damaged,
            alerts=self.alerts.doubts,
        )
        loop = XmAccountLoop(
            steps, account_ref=self.ref, settings=rules.loop, clock=self.clock, monotonic=self.monotonic
        )
        self.pulse = XmPulse(account_ref=self.ref, view=lambda: loop.view, clock=self.clock, monotonic=self.monotonic)
        return AssembledXm(loop=loop, pulse=self.pulse)


def assemble(
    ground: XmGround,
    *,
    session: DevelopmentSession,
    connection: XmConnection,
    control: ControlSide,
    execution: ExecutionSide,
    keyring: HmacKeyRing,
    kill_switch: KillSwitch,
    alerts: AlertsPath,
    rules: XmRules,
    world: World,
    awaited: Awaited,
) -> AssembledXm:
    """``ValueError`` si un contrôle d'entrée manque, ou si les entrées n'emploient pas les réglages du risque des
    fermetures ; ``ClockError`` si l'heure du compte est déclarée en UTC alors que ses lectures ne se disent pas
    simulées. Rien n'est lu ni écrit ici : la boucle commence au premier passage."""
    return _Assembly(
        ground,
        session=session,
        connection=connection,
        control=control,
        execution=execution,
        keyring=keyring,
        kill_switch=kill_switch,
        alerts=alerts,
        rules=rules,
        world=world,
        awaited=awaited,
    ).assemble()


__all__ = [
    "AlertsPath",
    "AssembledXm",
    "Awaited",
    "ControlSide",
    "EntryWay",
    "ExecutionSide",
    "JudgedIntents",
    "ReadingLimiter",
    "StopCopy",
    "World",
    "XmRules",
    "assemble",
]
