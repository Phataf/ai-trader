"""Journal durable des commandes sur PostgreSQL (jalon 1.7.3, migration 0018) : port ``CommandJournal`` du connecteur,
par typage structurel (``storage`` n'importe pas ``mt5``), et lecture des états par le contrôle.

- **Écriture** (``move``). Un passage voulu porte un identifiant, tiré une fois. Si la liaison tombe, l'issue est
  inconnue : la fonction est rappelée avec le même identifiant et le même contenu, au plus ``move_attempts`` fois en
  tout. Rien n'est relu pour conclure : une transaction de l'ancienne liaison peut encore être en cours de validation,
  et le rappel l'attend. **Une nouvelle tentative d'écriture n'envoie jamais rien au courtier** : ``move`` n'écrit que
  l'état ; sans confirmation, il lève, et l'appelant n'envoie pas.
- **Issue d'une entrée** (``move_entry``) : le compte rendu qui porte le numéro d'ordre s'écrit dans la même
  transaction, après le passage : les deux, ou aucun. Un numéro déjà rattaché à une autre entrée du compte ne s'écrit
  pas, ni un second numéro pour la même entrée ; l'issue s'écrit seule, et l'appelant l'apprend.
- **Numéro retrouvé après coup** (``attach_number``) : pour une entrée dont l'issue est déjà écrite, sous le bail,
  selon la même règle. L'issue ne change pas.
- **Départ d'une sortie** : la même instruction écrit ``SENDING``, puis bat le bail. Tout ou rien ; sa réussite vaut
  preuve du bail (``lease_window``), datée d'avant l'appel. Une seule exception : si la ligne du bail est occupée au
  premier appel, la base annule tout, et le passage s'écrit seul, sans renouvellement ; une sortie n'attend donc pas la
  fin d'une autre écriture. Un refus du battement, ou une réponse perdue avant, n'y mène jamais : rien ne part. Une
  entrée ne renouvelle rien.
- **Refus** (``CommandMoveRefusedError``) : certain, rien n'est écrit, jamais retenté.
- **``SENDING`` peut-être écrit, jamais envoyé** : une coupure plus longue que le battement du bail fait refuser le
  rappel, même si le premier appel a tenu. Le journal critique ``command_journal.sending_written_not_sent`` le dit. Au
  démarrage suivant, la commande passe ``UNKNOWN``, puis se réconcilie.
- **Intégralité** : une suite trouée, tronquée, sans tête ou incohérente lève ``CommandJournalIntegrityError``, avec un
  journal critique. Elle ne se lit jamais ``PENDING``.
- **Balayage** (``expire_overdue``) : écrit ``EXPIRED`` sur ce qui est échu et n'a jamais été remis. Les sorties passent
  d'abord, et rien de ce qui bloque les entrées du compte ne l'arrête.
- **Écart d'horloge** : constaté entre l'horloge du connecteur et celle de la base, jamais une cause de refus.

**Délais.** ``lock_timeout`` et ``statement_timeout`` bornent l'attente de l'appelant ; ils ne bornent pas la durée
pendant laquelle une autre transaction détient un verrou.

Une seule instruction de lecture rend les états **et** leur vérification : elle voit un seul instantané, quel que soit
le niveau d'isolation de la transaction de l'appelant.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, Final
from uuid import UUID

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError, OperationalError, SQLAlchemyError

from traderia.config.loading import ConfigError, read_yaml
from traderia.core.contracts import ExecutionReport, OrderCommand
from traderia.core.contracts.enums import ClockCheck, CommandStatus
from traderia.core.ids import uuid7
from traderia.core.ports import Clock
from traderia.observability.logging import get_logger

from . import roles as r
from .budget import ConnectorLease, LeaseError
from .records import ContractStore, RecordError, _load

_log = get_logger(__name__)

DEFAULT_SETTINGS_PATH: Final = Path("config/storage/command_journal.yaml")
DEFAULT_LOCK_TIMEOUT: Final = timedelta(seconds=2)
DEFAULT_STATEMENT_TIMEOUT: Final = timedelta(seconds=5)
RENEWAL_LOCK_TIMEOUT: Final = timedelta(milliseconds=250)
"""Attente de verrou du départ renouvelé, pour sa seule transaction. Au-delà, le passage s'écrit seul."""
REASON_MAX: Final = 500  # contrainte de la table
NO_REASON: Final = "motif absent"
OVERDUE_REASON: Final = "échéance dépassée, jamais remise"
_BOUNDS: Final[Mapping[str, tuple[int, int]]] = {
    "move_attempts": (1, 5),
    "clock_gap_finding_seconds": (1, 60),
    "clock_gap_warning_period_seconds": (10, 3600),
    "expiry_sweep_period_seconds": (1, 60),
}
_NO_OUTCOME: Final = frozenset({CommandStatus.SENDING, CommandStatus.UNKNOWN})
_LOST_STATES: Final = frozenset({"57P01", "57P02", "57P03"})  # serveur arrêté, tombé ou en cours de démarrage
_LOCK_NOT_AVAILABLE: Final = "55P03"  # verrou non obtenu à temps, ou refus du battement (0007)
_LOCK_WAIT_CUT_BY: Final = "ProcessInterrupts"
"""Fonction de PostgreSQL qui coupe une attente de verrou trop longue. Un refus écrit en PL/pgSQL en nomme une autre.

**Une montée de version de PostgreSQL peut changer ce nom.** L'exception se ferme alors d'elle-même : une sortie attend
de nouveau derrière une ligne occupée. ``test_pg_exit_renewal.py`` le voit, car il échoue sur une ligne vraiment occupée
(``test_the_joint_statement_writes_nothing_while_the_row_is_held``)."""


class CommandJournalError(RuntimeError):
    """Journal injoignable, ou écriture sans confirmation. L'appelant n'envoie rien."""


class CommandJournalIntegrityError(CommandJournalError):
    """Suite d'états abîmée : aucun état ne s'en déduit."""


class MoveRefusal(StrEnum):
    """Refus de ``tia.move_command`` (``roles.COMMAND_JOURNAL_REFUSALS``)."""

    UNKNOWN_COMMAND = "UNKNOWN_COMMAND"
    STATE_CHANGED = "STATE_CHANGED"
    TRANSITION_REUSED = "TRANSITION_REUSED"
    LEASE_NOT_HELD = "LEASE_NOT_HELD"
    LEASE_STALE = "LEASE_STALE"
    JOURNAL_UNCERTAIN = "JOURNAL_UNCERTAIN"
    EXPIRED = "EXPIRED"
    NOT_YET_EXPIRED = "NOT_YET_EXPIRED"
    CLOCK_BEFORE_COMMAND = "CLOCK_BEFORE_COMMAND"
    OPENING_NOT_AUDITED = "OPENING_NOT_AUDITED"
    INTENT_WITHOUT_OUTCOME = "INTENT_WITHOUT_OUTCOME"


_REFUSALS: Final = {sqlstate: MoveRefusal(name) for name, sqlstate in r.COMMAND_JOURNAL_REFUSALS.items()}
_LEASE_REFUSALS: Final = frozenset({MoveRefusal.LEASE_NOT_HELD, MoveRefusal.LEASE_STALE})

_NOTHING_WRITTEN: Final = frozenset(
    {
        MoveRefusal.UNKNOWN_COMMAND,
        MoveRefusal.STATE_CHANGED,
        MoveRefusal.JOURNAL_UNCERTAIN,
        MoveRefusal.EXPIRED,
        MoveRefusal.NOT_YET_EXPIRED,
        MoveRefusal.CLOCK_BEFORE_COMMAND,
        MoveRefusal.OPENING_NOT_AUDITED,
        MoveRefusal.INTENT_WITHOUT_OUTCOME,
    }
)
"""Refus qui prouvent que le passage voulu n'est pas écrit, même après une première tentative à la réponse perdue.
**Cette liste dépend de l'ordre des vérifications de ``tia.move_command`` (migration 0018)** : la fonction juge le bail,
puis cherche le passage déjà écrit, puis fait les autres vérifications. Un refus du bail peut donc suivre une première
tentative qui a tenu : il ne prouve rien. Les refus listés viennent après cette recherche, sauf ``UNKNOWN_COMMAND``, qui
ne dépend pas de la tentative. ``JOURNAL_UNCERTAIN`` dépend de plus du **verrou des entrées du compte, pris avant toute
lecture** : le rappel attend la fin de la première tentative, puis la voit. ``OPENING_NOT_AUDITED`` et
``INTENT_WITHOUT_OUTCOME`` viennent après ce verrou et cette recherche, comme lui. ``TRANSITION_REUSED`` est un défaut :
il ne prouve rien. Si l'ordre ou ce verrou change, cette liste devient fausse. Un refus nouveau n'y entre pas de
lui-même."""


class CommandMoveRefusedError(CommandJournalError):
    """Refus de la base : rien n'est écrit par cet appel, et c'est certain."""

    def __init__(self, refusal: MoveRefusal) -> None:
        super().__init__(f"changement d'état refusé : {refusal.value}")
        self.refusal = refusal


def nothing_was_written(error: Exception) -> bool:
    """Vrai si cette erreur d'une écriture prouve que rien n'est écrit ; toute autre erreur laisse un doute."""
    return isinstance(error, CommandMoveRefusedError) and error.refusal in _NOTHING_WRITTEN


@dataclass(frozen=True, slots=True, kw_only=True)
class CommandJournalSettings:
    move_attempts: int
    clock_gap_finding_seconds: int
    clock_gap_warning_period_seconds: int
    expiry_sweep_period_seconds: int

    def __post_init__(self) -> None:
        for name, (low, high) in _BOUNDS.items():
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                raise ValueError(f"{name} : entier de {low} à {high} attendu")


def load_command_journal_settings(path: Path = DEFAULT_SETTINGS_PATH) -> CommandJournalSettings:
    """Réglages lus dans le fichier ; absent, incomplet ou hors bornes : ``ConfigError``, jamais une valeur supposée."""
    data = read_yaml(path)
    if set(data) != set(_BOUNDS):
        raise ConfigError(f"{path} : champs attendus {', '.join(_BOUNDS)}")
    try:
        return CommandJournalSettings(**data)
    except ValueError as error:
        raise ConfigError(f"{path} : {error}") from error


@dataclass(frozen=True, slots=True, kw_only=True)
class CommandState:
    """Dernier état d'une commande. Sans ligne au journal, elle est ``PENDING``, numéro 0, sans heure ni motif."""

    command_id: UUID
    kind: str  # « order » ou « management »
    account_ref: str
    created_at: datetime
    expires_at: datetime
    seq: int
    status: CommandStatus
    reason: str | None
    noted_at: datetime | None  # horloge du connecteur
    clock_stepped_back: bool

    @property
    def is_entry(self) -> bool:
        return self.kind == "order"


# ``intact`` : la tête et les lignes disent la même chose, les numéros se suivent, chaque départ est l'arrivée
# précédente, et le compte est partout celui de la commande.
_STATES: Final = """SELECT s.command_id, s.kind, s.account_ref, s.created_at, s.expires_at, s.seq, s.status, s.reason,
       s.noted_at, s.clock_stepped_back,
       coalesce(s.status IS NOT NULL AND j.steps = coalesce(h.last_seq, 0) AND coalesce(j.chained, true)
           AND coalesce(h.account_ref = s.account_ref, true), false) AS intact
FROM tia.command_states AS s
LEFT JOIN tia.command_journal_heads AS h ON h.command_id = s.command_id
LEFT JOIN LATERAL (
    SELECT count(*) AS steps, bool_and(step.seq = step.place AND step.account_ref = s.account_ref
        AND step.before_status = coalesce(step.previous, 'PENDING')) AS chained
    FROM (
        SELECT t.seq, t.account_ref, t.before_status, lag(t.after_status) OVER (ORDER BY t.seq) AS previous,
               row_number() OVER (ORDER BY t.seq) AS place
        FROM tia.command_transitions AS t WHERE t.command_id = s.command_id
    ) AS step
) AS j ON true
"""
_BY_ACCOUNT: Final = text(_STATES + "WHERE s.account_ref = :account_ref ORDER BY s.created_at, s.command_id")
_BY_COMMAND: Final = text(_STATES + "WHERE s.command_id = ANY(:command_ids)")
_MOVE: Final = text(
    "SELECT moved_seq, moved_recorded_at FROM tia.move_command(:transition_id, :command_id, :before, :after, :reason, "
    ":noted_at, NULL, CAST(:tickets_before AS bigint[]), :process_id, :generation)"
)
_NUMBERS_BEFORE: Final = text(
    "SELECT t.command_id, t.tickets_before FROM tia.command_transitions AS t "
    "WHERE t.account_ref = :account_ref AND t.after_status = 'SENDING' AND t.command_id = ANY(:command_ids)"
)
# Une entrée a un seul numéro d'ordre, et un numéro une seule entrée. Une ligne sans numéro ne contredit rien.
_NUMBER_REFUSED: Final = text(
    "SELECT EXISTS (SELECT 1 FROM tia.execution_reports WHERE account_ref = :account_ref "
    "AND (order_ticket = :order_ticket) <> (command_id = :command_id)) AS refused"
)
_WITHOUT_NUMBER: Final = text(
    "SELECT o.payload, o.payload_sha256 FROM tia.order_commands AS o WHERE o.command_id = ANY(:command_ids) "
    "AND NOT EXISTS (SELECT 1 FROM tia.execution_reports AS r "
    "WHERE r.command_id = o.command_id AND r.order_ticket IS NOT NULL) ORDER BY o.created_at, o.command_id"
)
_HOLD_LEASE: Final = text("SELECT tia.heartbeat_connector_lease(:terminal, :process, :generation)")
_EXECUTED: Final = frozenset({CommandStatus.SENT, CommandStatus.FILLED, CommandStatus.PARTIALLY_FILLED})
_RENEWING_MOVE: Final = text(
    "SELECT m.moved_seq, m.moved_recorded_at, tia.heartbeat_connector_lease(:terminal_ref, :process_id, :generation) "
    "FROM tia.move_command(:transition_id, :command_id, :before, :after, :reason, :noted_at, NULL, NULL, :process_id, "
    ":generation) AS m"
)
"""Une instruction, donc une transaction. Le passage donne la ligne sur laquelle le battement s'évalue : il vient
d'abord, et un bail muet depuis 30 s est refusé comme avant, au lieu d'être rajeuni."""
_LAST_STOP_MOVE: Final = text(
    "SELECT max(t.noted_at) FROM tia.command_transitions AS t "
    "JOIN tia.management_commands AS m ON m.command_id = t.command_id "
    "WHERE t.account_ref = :account_ref AND t.after_status = 'SENDING' AND m.action = 'MOVE_STOP' "
    "AND (m.payload::jsonb ->> 'position_ticket')::bigint = :ticket AND t.command_id <> :excluding"
)


@dataclass(frozen=True, slots=True, kw_only=True)
class ExecutedEntry:
    """Une entrée que le journal dit partie ou exécutée."""

    command: OrderCommand
    status: CommandStatus


@dataclass(frozen=True, slots=True)
class _Reading:
    states: tuple[CommandState, ...]  # suites entières seulement
    damaged: tuple[tuple[UUID, str], ...]  # commande et compte des autres


class _Limits:
    """Délais posés dans la transaction de l'appelant."""

    def __init__(self, lock_timeout: timedelta, statement_timeout: timedelta) -> None:
        self._statements = tuple(
            text(f"SET LOCAL {name} = {_milliseconds(delay)}")
            for name, delay in (("lock_timeout", lock_timeout), ("statement_timeout", statement_timeout))
        )

    def apply(self, connection: Connection) -> None:
        for statement in self._statements:
            connection.execute(statement)


def _milliseconds(delay: timedelta) -> int:
    value = int(delay.total_seconds() * 1000)
    if value < 1:
        raise ValueError("délai d'au moins une milliseconde")
    return value


def _read(connection: Connection, statement: Any, parameters: Mapping[str, object]) -> _Reading:
    states: list[CommandState] = []
    damaged: list[tuple[UUID, str]] = []
    for row in connection.execute(statement, parameters).all():
        if not row.intact:
            damaged.append((row.command_id, row.account_ref))
            continue
        states.append(
            CommandState(
                command_id=row.command_id,
                kind=row.kind,
                account_ref=row.account_ref,
                created_at=row.created_at,
                expires_at=row.expires_at,
                seq=row.seq,
                status=CommandStatus(row.status),
                reason=row.reason,
                noted_at=row.noted_at,
                clock_stepped_back=row.clock_stepped_back,
            )
        )
    return _Reading(tuple(states), tuple(damaged))


def _tell_damaged(damaged: Sequence[tuple[UUID, str]]) -> None:
    for account_ref in dict.fromkeys(account for _, account in damaged):
        _log.critical(
            "command_journal.integrity_broken",
            account_ref=account_ref,
            command_ids=[str(command_id) for command_id, account in damaged if account == account_ref],
        )


def _entire(reading: _Reading) -> tuple[CommandState, ...]:
    if reading.damaged:
        _tell_damaged(reading.damaged)
        raise CommandJournalIntegrityError(f"journal des commandes abîmé : {len(reading.damaged)} suite(s)")
    return reading.states


class PgCommandStates:
    """États des commandes lus par le contrôle ; un moteur connecté sous ``tia_control``."""

    def __init__(
        self,
        engine: Engine,
        *,
        lock_timeout: timedelta = DEFAULT_LOCK_TIMEOUT,
        statement_timeout: timedelta = DEFAULT_STATEMENT_TIMEOUT,
    ) -> None:
        self._engine = engine
        self._limits = _Limits(lock_timeout, statement_timeout)

    def entries(self, account_ref: str) -> tuple[CommandState, ...]:
        """Ordres d'entrée du compte. Une seule suite abîmée, même celle d'une sortie, rend tout le journal du compte
        incertain : ``CommandJournalIntegrityError``."""
        return tuple(state for state in self.commands(account_ref) if state.is_entry)

    def commands(self, account_ref: str) -> tuple[CommandState, ...]:
        """Toutes les commandes du compte, entrées et sorties ; même refus d'un journal abîmé."""
        return _entire(self._own(_BY_ACCOUNT, {"account_ref": account_ref}))

    def states_of(
        self, command_ids: Iterable[UUID], *, connection: Connection | None = None
    ) -> Mapping[UUID, CommandState]:
        """États lus en une fois ; une commande absente de la base est absente du résultat. ``connection`` : celle de
        l'appelant, qui tient déjà un verrou. Une seconde connexion du même groupe pourrait l'attendre sans fin."""
        parameters = {"command_ids": list(command_ids)}
        if connection is None:
            reading = self._own(_BY_COMMAND, parameters)
        else:
            try:
                reading = _read(connection, _BY_COMMAND, parameters)
            except SQLAlchemyError as error:
                raise CommandJournalError("lecture du journal des commandes impossible") from error
        return {state.command_id: state for state in _entire(reading)}

    def _own(self, statement: Any, parameters: Mapping[str, object]) -> _Reading:
        try:
            with self._engine.begin() as connection:
                self._limits.apply(connection)
                return _read(connection, statement, parameters)
        except SQLAlchemyError as error:
            raise CommandJournalError("lecture du journal des commandes impossible") from error


class PgCommandJournal:
    """Journal du connecteur, sous le bail de son compte ; un moteur connecté sous ``tia_exec`` (celui du bail)."""

    def __init__(
        self,
        lease: ConnectorLease,
        *,
        clock: Clock,
        settings: CommandJournalSettings,
        clock_check: ClockCheck,
        lock_timeout: timedelta = DEFAULT_LOCK_TIMEOUT,
        statement_timeout: timedelta = DEFAULT_STATEMENT_TIMEOUT,
    ) -> None:
        self._lease = lease
        self._clock = clock
        self._settings = settings
        self._limits = _Limits(lock_timeout, statement_timeout)
        self._renewal_limits = _Limits(min(lock_timeout, RENEWAL_LOCK_TIMEOUT), statement_timeout)
        self._waiting_exits: set[UUID] = set()  # sorties lues ``PENDING``, dont le départ renouvelle le bail
        self._states = PgCommandStates(lease.engine, lock_timeout=lock_timeout, statement_timeout=statement_timeout)
        self._gaps = _ClockGaps(lease.account_ref, settings, clock_check)

    # --- port ``CommandJournal`` ---

    def status(self, command_id: UUID) -> CommandStatus | None:
        """``None`` : la base ne connaît pas cette commande. Une suite abîmée lève, elle n'est jamais ``PENDING``."""
        state = self._states.states_of([command_id]).get(command_id)
        if state is None:
            return None
        if not state.is_entry and state.status is CommandStatus.PENDING:
            self._waiting_exits.add(command_id)
        return state.status

    def move(self, command_id: UUID, before: CommandStatus, after: CommandStatus, reason: str) -> None:
        self._move(command_id, before, after, reason, noted_at=self._clock.now())

    # --- port ``StartJournal`` ---

    def start_entry(self, command_id: UUID, reason: str, numbers_before: frozenset[int]) -> None:
        """Écrit ``PENDING -> SENDING`` et, dans la même ligne, ce que le compte portait juste avant l'envoi."""
        self._move(
            command_id,
            CommandStatus.PENDING,
            CommandStatus.SENDING,
            reason,
            noted_at=self._clock.now(),
            numbers_before=numbers_before,
        )

    def numbers_before(self, command_ids: Iterable[UUID]) -> Mapping[UUID, frozenset[int] | None]:
        """Ce que le compte portait avant chaque envoi. ``None`` : cette ligne n'a pas de liste. Une commande jamais
        partie est absente du résultat."""
        wanted = {"account_ref": self._lease.account_ref, "command_ids": list(command_ids)}
        try:
            with self._lease.engine.begin() as connection:
                self._limits.apply(connection)
                rows = connection.execute(_NUMBERS_BEFORE, wanted).all()
        except SQLAlchemyError as error:
            raise CommandJournalError("lecture des numéros d'avant l'envoi impossible") from error
        return {row.command_id: None if row.tickets_before is None else frozenset(row.tickets_before) for row in rows}

    # --- port ``EntryJournal`` ---

    def move_entry(
        self, command_id: UUID, before: CommandStatus, after: CommandStatus, reason: str, report: ExecutionReport
    ) -> bool:
        """Écrit l'issue d'une entrée et son compte rendu dans la même transaction. ``False`` : l'issue est écrite sans
        lui, car ce numéro est à une autre entrée du compte, ou celle-ci en a déjà un autre."""
        if (report.command_id, report.account_ref) != (command_id, self._lease.account_ref):
            raise ValueError("compte rendu d'une autre commande ou d'un autre compte")
        if after is CommandStatus.SENDING:  # le départ d'une sortie n'écrit aucun compte rendu : il serait perdu
            raise ValueError("un départ n'a encore aucune issue à rapporter")
        return self._move(command_id, before, after, reason, noted_at=self._clock.now(), report=report)

    # --- port ``NumberStore`` ---

    def executed_without_number(self) -> tuple[ExecutedEntry, ...]:
        """Entrées du compte parties ou exécutées, dont aucun numéro d'ordre n'est écrit. Une suite abîmée n'y est pas :
        elle retient déjà les entrées par ailleurs (``unsettled``)."""
        states = self._states._own(_BY_ACCOUNT, {"account_ref": self._lease.account_ref}).states
        executed = {s.command_id: s.status for s in states if s.is_entry and s.status in _EXECUTED}
        if not executed:
            return ()
        try:
            with self._lease.engine.begin() as connection:
                self._limits.apply(connection)
                rows = connection.execute(_WITHOUT_NUMBER, {"command_ids": list(executed)}).all()
            commands = [_load(OrderCommand, row.payload, row.payload_sha256, "order_commands") for row in rows]
        except (SQLAlchemyError, RecordError) as error:
            raise CommandJournalError("lecture des entrées sans numéro d'ordre impossible") from error
        return tuple(ExecutedEntry(command=one, status=executed[one.command_id]) for one in commands)

    def attach_number(self, report: ExecutionReport) -> bool:
        """Écrit un numéro retrouvé. Le battement garde la ligne du bail jusqu'à la fin de la transaction : un programme
        remplacé n'écrit rien. Il ne rafraîchit pas la preuve locale, et son refus n'exclut personne : après une attente
        trop longue, la base rend le même code."""
        if report.account_ref != self._lease.account_ref:
            raise ValueError("compte rendu d'un autre compte")
        try:
            self._lease.refuse_if_excluded("attach_number")
            holder = {
                "terminal": self._lease.terminal_ref,
                "process": self._lease.process_id,
                "generation": self._lease.token(),
            }
            with self._lease.engine.begin() as connection:
                self._limits.apply(connection)
                connection.execute(_HOLD_LEASE, holder)
                return self._attach(connection, report)
        except (LeaseError, SQLAlchemyError, RecordError) as error:
            raise CommandJournalError("écriture d'un numéro d'ordre retrouvé impossible") from error

    # --- balayage ---

    def unsettled(self, account_ref: str) -> Mapping[UUID, CommandStatus | None]:
        """Commandes du compte, entrées et sorties, sans issue certaine : ``SENDING`` ou ``UNKNOWN``. Une suite abîmée
        est rendue sans état (``None``), avec un journal critique : elle retient les entrées, sans empêcher de
        reconstruire ce qui concerne les autres commandes."""
        if account_ref != self._lease.account_ref:
            raise ValueError("lecture d'un autre compte que celui du bail")
        reading = self._states._own(_BY_ACCOUNT, {"account_ref": account_ref})
        _tell_damaged(reading.damaged)
        found: dict[UUID, CommandStatus | None] = {command_id: None for command_id, _ in reading.damaged}
        found.update({state.command_id: state.status for state in reading.states if state.status in _NO_OUTCOME})
        return found

    def expire_overdue(self, account_ref: str, now: datetime) -> tuple[UUID, ...]:
        """Écrit ``EXPIRED`` sur chaque commande du compte échue à ``now`` et jamais remise ; rend leurs identifiants.
        Les sorties d'abord. Une commande prise entre-temps, refusée ou abîmée n'arrête pas les suivantes ; un bail
        perdu ou une base injoignable arrête le passage, et le suivant reprend."""
        if account_ref != self._lease.account_ref:
            raise ValueError("balayage d'un autre compte que celui du bail")
        if now.utcoffset() is None:
            raise ValueError("instant sans fuseau")
        reading = self._states._own(_BY_ACCOUNT, {"account_ref": account_ref})
        _tell_damaged(reading.damaged)
        due = [s for s in reading.states if s.status is CommandStatus.PENDING and s.expires_at <= now]
        due.sort(key=lambda state: (state.is_entry, state.expires_at, state.command_id))
        expired: list[UUID] = []
        for state in due:
            self._tell_late_exit(state, now)
            try:
                self._move(state.command_id, CommandStatus.PENDING, CommandStatus.EXPIRED, OVERDUE_REASON, noted_at=now)
            except CommandMoveRefusedError as error:
                if error.refusal is MoveRefusal.LEASE_NOT_HELD:
                    raise
                self._tell_not_expired(state, error.refusal)
                continue
            expired.append(state.command_id)
        return tuple(expired)

    def _tell_late_exit(self, state: CommandState, now: datetime) -> None:
        late = now - state.expires_at
        if not state.is_entry and late > timedelta(seconds=self._settings.expiry_sweep_period_seconds):
            _log.critical(
                "command_journal.exit_expiry_late",
                command_id=str(state.command_id),
                account_ref=state.account_ref,
                late_seconds=int(late.total_seconds()),
            )

    @staticmethod
    def _tell_not_expired(state: CommandState, refusal: MoveRefusal) -> None:
        context = {"command_id": str(state.command_id), "account_ref": state.account_ref, "refusal": refusal.value}
        if refusal is MoveRefusal.STATE_CHANGED:  # un envoi ou un autre passage l'a emporté
            _log.info("command_journal.expiry_overtaken", **context)
        elif state.is_entry:
            _log.warning("command_journal.expiry_refused", **context)
        else:
            _log.critical("command_journal.expiry_refused", **context)

    # --- port ``LastStopMove`` ---

    def last_stop_move(self, account_ref: str, position_ticket: int, excluding: UUID) -> datetime | None:
        """Heure du dernier départ d'un autre déplacement de stop de cette position ; ``None`` : aucun."""
        try:
            with self._lease.engine.begin() as connection:
                self._limits.apply(connection)
                found: datetime | None = connection.execute(
                    _LAST_STOP_MOVE,
                    {"account_ref": account_ref, "ticket": position_ticket, "excluding": excluding},
                ).scalar_one()
        except SQLAlchemyError as error:
            raise CommandJournalError("lecture du dernier déplacement de stop impossible") from error
        return found

    # --- écriture ---

    def _move(
        self,
        command_id: UUID,
        before: CommandStatus,
        after: CommandStatus,
        reason: str,
        *,
        noted_at: datetime,
        report: ExecutionReport | None = None,
        numbers_before: frozenset[int] | None = None,
    ) -> bool:
        """Tous les appels de cette boucle portent les mêmes paramètres, compte rendu compris : la base n'écrit qu'une
        ligne de chaque. Le bail se renouvelle avec le départ d'une sortie dont l'état vient d'être lu ; sinon, rien ne
        change. Rend ``False`` si le compte rendu n'a pas pu être rattaché."""
        exit_leaves = after is CommandStatus.SENDING and command_id in self._waiting_exits
        self._waiting_exits.discard(command_id)
        try:
            generation = self._lease.token()
        except LeaseError as error:
            raise CommandMoveRefusedError(MoveRefusal.LEASE_NOT_HELD) from error
        parameters = {
            "transition_id": uuid7(),
            "command_id": command_id,
            "before": before.value,
            "after": after.value,
            "reason": _reason(reason),
            "noted_at": noted_at,
            "tickets_before": None if numbers_before is None else sorted(numbers_before),
            "process_id": self._lease.process_id,
            "generation": generation,
        }
        started = self._clock.now()
        for attempt in range(1, self._settings.move_attempts + 1):
            try:
                recorded_at, attached = (
                    self._leave(parameters, generation, first=attempt == 1)
                    if exit_leaves
                    else self._call(parameters, report)
                )
            except DBAPIError as error:
                refusal = _REFUSALS.get(_sqlstate(error))
                if refusal is not None:
                    if attempt > 1 and after is CommandStatus.SENDING and refusal in _LEASE_REFUSALS:
                        self._tell("command_journal.sending_written_not_sent", parameters, attempts=attempt)
                    raise CommandMoveRefusedError(refusal) from error
                if not connection_lost(error):
                    if exit_leaves and attempt > 1:  # un appel précédent, sans réponse, a peut-être tenu
                        self._tell("command_journal.write_unconfirmed", parameters, attempts=attempt)
                    raise CommandJournalError("écriture du journal des commandes refusée par la base") from error
                if attempt == self._settings.move_attempts:
                    self._tell("command_journal.write_unconfirmed", parameters, attempts=attempt)
                    raise CommandJournalError("écriture du journal des commandes sans confirmation") from error
            except (SQLAlchemyError, RecordError) as error:
                raise CommandJournalError("écriture du journal des commandes impossible") from error
            else:
                self._gaps.check(recorded_at, started=started, ended=self._clock.now())
                return attached
        raise CommandJournalError("aucune tentative d'écriture")  # exclu : ``move_attempts`` vaut au moins 1

    def _call(self, parameters: Mapping[str, object], report: ExecutionReport | None = None) -> tuple[datetime, bool]:
        return self._execute(_MOVE, parameters, self._limits, report)

    def _leave(self, parameters: Mapping[str, object], generation: int, *, first: bool) -> tuple[datetime, bool]:
        """Départ d'une sortie : passage et battement ensemble. La ligne du bail occupée est le seul repli : la base a
        annulé cet appel, le passage s'écrit seul, et la preuve d'avant reste celle que juge le contrôle final.
        ``first`` : après une réponse perdue, « rien n'est écrit » n'est plus certain, donc aucun repli."""
        asked_at = self._lease.monotonic()
        try:
            written = self._execute(
                _RENEWING_MOVE, {**parameters, "terminal_ref": self._lease.terminal_ref}, self._renewal_limits
            )
        except DBAPIError as error:
            if not first or not _lock_wait_cut(error):
                raise
            _log.warning(
                "command_journal.exit_not_renewed",
                command_id=str(parameters["command_id"]),
                account_ref=self._lease.account_ref,
            )
            return self._call(parameters)
        self._lease.renewed(asked_at, generation)
        return written

    def _execute(
        self, statement: Any, parameters: Mapping[str, object], limits: _Limits, report: ExecutionReport | None = None
    ) -> tuple[datetime, bool]:
        with self._lease.engine.begin() as connection:
            limits.apply(connection)
            row = connection.execute(statement, parameters).one()
            attached = report is None or self._attach(connection, report)
        recorded_at: datetime = row.moved_recorded_at
        return recorded_at, attached

    def _attach(self, connection: Connection, report: ExecutionReport) -> bool:
        """Le bail est tenu et la base vient de le vérifier : personne d'autre n'écrit de numéro pour ce compte."""
        found = connection.execute(
            _NUMBER_REFUSED,
            {
                "account_ref": report.account_ref,
                "order_ticket": report.order_ticket,
                "command_id": report.command_id,
            },
        ).one()
        if found.refused:
            return False
        # le même identifiant à chaque essai : une seule ligne
        ContractStore(self._lease.engine).put(report, connection=connection)
        return True

    def _tell(self, name: str, parameters: Mapping[str, object], *, attempts: int) -> None:
        _log.critical(
            name,
            command_id=str(parameters["command_id"]),
            account_ref=self._lease.account_ref,
            before=parameters["before"],
            after=parameters["after"],
            attempts=attempts,
        )


class _ClockGaps:
    """Constat d'écart entre l'horloge du poste et celle de la base. L'heure de la base doit tomber pendant l'appel,
    élargi du seuil de chaque côté : une attente dans la base n'est pas un écart. Tant que l'horloge n'est pas
    qualifiée, un avertissement au plus par période ; il porte le nombre de constats et le plus grand depuis le
    précédent."""

    def __init__(self, account_ref: str, settings: CommandJournalSettings, clock_check: ClockCheck) -> None:
        self._account_ref = account_ref
        self._threshold = settings.clock_gap_finding_seconds
        self._period = timedelta(seconds=settings.clock_gap_warning_period_seconds)
        self._check = clock_check
        self._lock = threading.Lock()
        self._warned_at: datetime | None = None
        self._findings = 0
        self._worst = 0.0

    def check(self, recorded_at: datetime, *, started: datetime, ended: datetime) -> None:
        gap = max(started - recorded_at, recorded_at - ended, timedelta(0)).total_seconds()
        if gap <= self._threshold:
            return
        with self._lock:
            self._findings += 1
            self._worst = max(self._worst, gap)
            held = self._warned_at is not None and timedelta(0) <= ended - self._warned_at < self._period
            if self._check is ClockCheck.UNQUALIFIED and held:
                return
            findings, worst = self._findings, self._worst
            self._findings, self._worst, self._warned_at = 0, 0.0, ended
        _log.warning(
            "command_journal.clock_gap",
            account_ref=self._account_ref,
            gap_seconds=gap,
            max_gap_seconds=worst,
            findings=findings,
            threshold_seconds=self._threshold,
            clock_check=self._check.value,
        )


def _reason(reason: str) -> str:
    """Un motif ne fait jamais échouer une écriture : caractère nul retiré (refusé par la base), longueur bornée."""
    return reason.replace("\x00", "").strip()[:REASON_MAX] or NO_REASON


def _sqlstate(error: DBAPIError) -> str:
    return str(getattr(error.orig, "sqlstate", None) or "")


def _lock_wait_cut(error: DBAPIError) -> bool:
    """La ligne est tenue ailleurs, à coup sûr. Le battement refuse sous le même code ; seule la fonction du serveur les
    distingue. Absente ou inconnue : non."""
    told_by = getattr(getattr(error.orig, "diag", None), "source_function", None)
    return _sqlstate(error) == _LOCK_NOT_AVAILABLE and told_by == _LOCK_WAIT_CUT_BY


def connection_lost(error: DBAPIError) -> bool:
    """La liaison est tombée : issue inconnue. Toute autre erreur vient du serveur, qui a annulé la transaction."""
    sqlstate = _sqlstate(error)
    if sqlstate:
        return sqlstate.startswith("08") or sqlstate in _LOST_STATES
    return error.connection_invalidated or isinstance(error, OperationalError)


__all__ = [
    "CommandJournalError",
    "CommandJournalIntegrityError",
    "CommandJournalSettings",
    "CommandMoveRefusedError",
    "CommandState",
    "ExecutedEntry",
    "MoveRefusal",
    "PgCommandJournal",
    "PgCommandStates",
    "connection_lost",
    "load_command_journal_settings",
    "nothing_was_written",
]
