"""Arrêt d'urgence à deux niveaux (jalon 1.8.2 ; AC1-19 ; ADR 0008, 0023 et 0027). Aucune IA, aucune base.

Arrêter ne dépend de rien :

- ``engage`` retient l'arrêt en mémoire, écrit le verrou lu par le gardien, **puis** seulement le journal. Un journal
  illisible, lent ou absent n'empêche donc ni la pause des entrées ni la fermeture par le gardien ; ce qui a échoué est
  rendu à l'appelant (alerte) et repris par ``sync``.
- Le journal est un fichier local chaîné, jamais PostgreSQL : les tables ``kill_switch_*`` n'en seront qu'une copie.
- Ce module ne ferme aucune position et n'envoie aucun ordre : ``CLOSE_ALL_AND_LOCK`` agit par le verrou, que le
  gardien applique seul (voie d'exception de l'ADR 0027).

Repartir exige le propriétaire :

- chaque arrêt reste actif jusqu'à un ``RearmDocument`` signé qui le vise (``lock_command_id`` et niveau) ; le niveau
  en vigueur est celui du plus fort arrêt non levé. Lever un arrêt n'en lève jamais un autre, antérieur ou ultérieur ;
- un document sert une fois, pour les comptes qu'il nomme, dans sa fenêtre de validité ;
- un verrou posé par le gardien est repris comme un arrêt d'origine ``GUARDIAN``, pour que le propriétaire puisse le
  viser ; un verrou effacé est reposé tant qu'un arrêt est actif ;
- le verrou du budget global de perte est un autre mécanisme : aucun réarmement ne le touche (ADR 0025 et 0028).

Le gardien écrit les verrous à tout instant, sans verrou commun avec Python : le port ne lui écrase jamais un fichier,
et garde sur le disque chaque verrou recouvert (« écarté ») jusqu'à ce que le journal le connaisse. Un arrêt brutal du
service n'en fait donc oublier aucun.

Au moindre doute (journal absent, vide ou illisible, verrou illisible, compte inconnu), ``state`` rend le plus fort
arrêt connu, ou ``None`` : ``check_kill_switch`` refuse alors toute entrée. Un journal absent n'est jamais pris pour un
premier démarrage : seul ``initialise_journal``, commande d'administration explicite, écrit l'enregistrement d'origine.
La restauration cohérente d'un état antérieur complet (journal, ancre et verrous) ne se voit pas ici : c'est le rôle
des points de contrôle extérieurs (ADR 0033, jalon 1.10).

``state`` n'attend le verrou du journal que ``STATE_READ_TIMEOUT`` secondes, puis répond sans lui. Les sorties et la
gestion des stops ne consultent pas ce module. Le service et la
CLI peuvent agir en même temps : le journal et les fichiers arbitrent, jamais la mémoire d'un processus.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Final, Protocol
from uuid import UUID

import structlog
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import ValidationError

from traderia.config import verify_document
from traderia.core.contracts import KillSwitchCommand, KillSwitchState, RearmDocument, SignedEnvelope
from traderia.core.contracts.enums import KillSwitchLevel, KillSwitchOrigin
from traderia.core.ids import uuid7
from traderia.core.ports import Clock, ClockRegressionError
from traderia.storage.chained_log import ChainedLog, ChainIntegrityError, Record

LEVEL_RANK: Final = {KillSwitchLevel.NONE: 0, KillSwitchLevel.PAUSE_ENTRIES: 1, KillSwitchLevel.CLOSE_ALL_AND_LOCK: 2}
CLOCK_TOLERANCE: Final = timedelta(seconds=2)
STATE_READ_TIMEOUT: Final = 0.5  # secondes : un contrôle d'entrée n'attend pas, il refuse
JOURNAL_TIMEOUT: Final = 2.0  # secondes : au-delà, l'arrêt reste en mémoire et au verrou, ``sync`` reprend
SYNC_PASSES: Final = 8
INITIALISED: Final = "kill_switch_initialised"
ENGAGED: Final = "kill_switch_engaged"
REARMED: Final = "kill_switch_rearmed"
REASON_MAX: Final = 500
CAUSE_PATTERN: Final = re.compile(r"[A-Z][A-Z0-9_]{2,39}")
AUTOMATIC_ORIGINS: Final = frozenset(
    {
        KillSwitchOrigin.RISK_ENGINE,
        KillSwitchOrigin.COMPLIANCE_ENGINE,
        KillSwitchOrigin.CONNECTOR,
        KillSwitchOrigin.WATCHDOG,
    }
)
JOURNAL_ERRORS: Final = (ChainIntegrityError, OSError)  # LockTimeoutError est une OSError

_log = structlog.get_logger(__name__)


class RearmRefusedError(Exception):
    """Document bien signé mais qui ne lève aucun arrêt actif : déjà utilisé, arrêt, niveau ou compte différent."""


class JournalNotInitialisedError(ChainIntegrityError):
    """Journal absent ou vide : premier démarrage non déclaré, ou fichiers perdus. Le service ne tranche pas."""


class LockError(Exception):
    """Verrou du gardien illisible ou impossible à écrire. Le message ne porte aucun numéro de compte."""


@dataclass(frozen=True, slots=True)
class Lock:
    """Contenu d'un verrou, sans numéro de compte (le contrôle ne connaît que les références de compte)."""

    level: KillSwitchLevel
    since: datetime
    origin: str
    reason: str


class LockPort(Protocol):
    """Verrous du gardien, un par compte ; mis en œuvre par ``traderia.mt5.guardian_locks``. Tout échec lève
    ``LockError``."""

    @property
    def accounts(self) -> tuple[str, ...]: ...

    def read(self, account_ref: str) -> Lock | None: ...

    def engage(self, account_ref: str, lock: Lock) -> None:
        """Pose ou relève le verrou ; ne l'abaisse jamais."""
        ...

    def release(
        self, account_ref: str, *, expected: Lock, remaining: Lock | None, authorization: SignedEnvelope
    ) -> None:
        """Retire exactement ``expected``, au vu du document signé, et laisse ``remaining`` à sa place."""
        ...

    def set_aside(self, account_ref: str) -> tuple[tuple[str, Lock], ...]:
        """Verrous recouverts ou écartés, encore sur le disque, chacun avec son jeton."""
        ...

    def forget(self, account_ref: str, token: str) -> None:
        """Efface un verrou écarté que le journal connaît."""
        ...


@dataclass(frozen=True, slots=True)
class _Stop:
    command: KillSwitchCommand
    lock: Lock
    lifted: Mapping[str, SignedEnvelope] = field(default_factory=dict)  # compte -> document qui a levé l'arrêt

    def covers(self, account_ref: str) -> bool:
        return not self.command.account_refs or account_ref in self.command.account_refs

    def active(self, account_ref: str) -> bool:
        return self.covers(account_ref) and account_ref not in self.lifted

    @property
    def rank(self) -> int:
        return LEVEL_RANK[self.command.level]


@dataclass(frozen=True, slots=True, kw_only=True)
class RecordedStop:
    """Un arrêt du journal, levé ou non. ``lifted`` : comptes pour lesquels un document signé l'a levé."""

    command: KillSwitchCommand
    lifted: frozenset[str]


@dataclass(frozen=True, slots=True)
class _History:
    stops: Mapping[UUID, _Stop]
    used: frozenset[str]  # documents déjà utilisés : identifiants et empreintes d'enveloppe
    last_at: datetime | None
    last_rearm_at: datetime | None


def _own_lock(command: KillSwitchCommand) -> Lock:
    return Lock(command.level, command.issued_at, command.origin.value, f"commande {command.command_id}")


def _parse_lock(data: Mapping[str, Any]) -> Lock:
    return Lock(
        KillSwitchLevel(data["level"]), datetime.fromisoformat(data["since"]), str(data["origin"]), str(data["reason"])
    )


def _dump_lock(lock: Lock) -> dict[str, str]:
    return {
        "level": lock.level.value,
        "since": lock.since.isoformat(),
        "origin": lock.origin,
        "reason": lock.reason,
    }


def _fold(records: Sequence[Record]) -> _History:
    """État rejoué depuis le journal ; tout enregistrement inattendu rend le journal inutilisable (échec fermé)."""
    stops: dict[UUID, _Stop] = {}
    used: set[str] = set()
    last_at: datetime | None = None
    last_rearm_at: datetime | None = None
    if not records:
        raise JournalNotInitialisedError("journal de l'arrêt d'urgence absent ou vide : initialisation requise")
    try:
        if records[0].body["kind"] != INITIALISED:
            raise ChainIntegrityError("journal de l'arrêt d'urgence : enregistrement d'origine absent")
        last_at = datetime.fromisoformat(records[0].body["at"])
        for record in records[1:]:
            body = record.body
            last_at = datetime.fromisoformat(body["at"])
            if body["kind"] == ENGAGED:
                command = KillSwitchCommand.model_validate(body["command"])
                stops[command.command_id] = _Stop(command, _parse_lock(body["lock"]))
            elif body["kind"] == REARMED:
                envelope = SignedEnvelope.model_validate(body["envelope"])
                document = RearmDocument.model_validate(envelope.payload)
                stop = stops[document.lock_command_id]
                lifted = {**stop.lifted, **dict.fromkeys(document.account_refs, envelope)}
                stops[document.lock_command_id] = _Stop(stop.command, stop.lock, lifted)
                used |= {str(document.document_id), str(body["envelope_sha256"])}
                last_rearm_at = last_at
            else:
                raise ChainIntegrityError("journal de l'arrêt d'urgence : enregistrement inattendu")
    except (KeyError, TypeError, ValueError, ValidationError) as error:
        raise ChainIntegrityError("journal de l'arrêt d'urgence : enregistrement illisible") from error
    return _History(stops, frozenset(used), last_at, last_rearm_at)


def _owners(history: _History, account: str, lock: Lock) -> list[_Stop]:
    """Arrêts du journal, levés ou non, dont ce verrou est la trace sur le disque."""
    return [stop for stop in history.stops.values() if stop.covers(account) and stop.lock == lock]


def _strongest(stops: Sequence[_Stop]) -> _Stop | None:
    """Plus fort arrêt ; à niveau égal, le plus ancien."""
    return max(stops, key=lambda stop: stop.rank, default=None)


class _AlreadyJournaledError(Exception):
    """Commande déjà au journal : rien à écrire."""


def initialise_journal(journal: Path, clock: Clock) -> None:
    """Premier démarrage d'un poste, déclaré par l'administrateur. Refusé si un journal existe déjà, ou si son ancre
    montre qu'il a existé. Ne lève rien : un verrou présent sera repris comme un arrêt actif."""

    def build(records: Sequence[Record]) -> Mapping[str, Any]:
        if records:
            raise ChainIntegrityError("journal de l'arrêt d'urgence déjà initialisé")
        return {"kind": INITIALISED, "at": clock.now().isoformat()}

    ChainedLog(journal, lock_timeout=JOURNAL_TIMEOUT).append(build)


def recorded_stops(journal: Path) -> tuple[RecordedStop, ...]:
    """Tous les arrêts du journal, levés compris, en lecture seule. Lève l'erreur du journal s'il est absent, vide ou
    illisible. Un arrêt encore en mémoire d'un autre processus n'y est pas ; son verrou, lui, se lit par ``state``."""
    history = _fold(ChainedLog(journal, lock_timeout=JOURNAL_TIMEOUT).read())
    return tuple(RecordedStop(command=stop.command, lifted=frozenset(stop.lifted)) for stop in history.stops.values())


class KillSwitch:
    def __init__(self, journal: Path, locks: LockPort, clock: Clock) -> None:
        self._journal = ChainedLog(journal, lock_timeout=JOURNAL_TIMEOUT)
        self._quick_journal = ChainedLog(journal, lock_timeout=STATE_READ_TIMEOUT)
        self._locks = locks
        self._clock = clock
        self._started_at = clock.now()
        self._pending: dict[UUID, _Stop] = {}  # arrêts pas encore au journal : actifs comme les autres
        self._seen: set[UUID] = set()
        self._memory = threading.Lock()
        self._files = threading.Lock()  # verrous : lecture puis écriture, sans attendre le journal
        self._syncing = threading.RLock()
        self._triggering = threading.Lock()
        try:
            self._seen.update(self._history().stops)
        except JOURNAL_ERRORS as error:  # un journal abîmé n'empêche pas d'arrêter ; ``state`` refuse les entrées
            _log.error("kill_switch_journal_unreadable", error=type(error).__name__)

    # --- lecture ----------------------------------------------------------------------------------------------------

    def _history(self) -> _History:
        return _fold(self._journal.read())

    def _stops(self, history: _History | None) -> list[_Stop]:
        with self._memory:
            pending = dict(self._pending)
        return list((pending | dict(history.stops) if history else pending).values())

    def active_stops(self, account_ref: str) -> tuple[KillSwitchCommand, ...]:
        """Arrêts à lever un par un pour ce compte ; lève l'erreur du journal s'il est illisible."""
        return tuple(stop.command for stop in self._stops(self._history()) if stop.active(account_ref))

    def state(self, account_ref: str) -> KillSwitchState | None:
        """Plus fort arrêt connu (mémoire, journal, verrou) ; ``None`` si rien n'est connu et que la lecture est
        incomplète."""
        history: _History | None = None
        lock: Lock | None = None
        certain = account_ref in self._locks.accounts
        # mémoire d'abord, journal ensuite : un arrêt qui passe de l'une à l'autre reste vu
        with self._memory:
            pending = dict(self._pending)
        try:
            history = _fold(self._quick_journal.read())
        except JOURNAL_ERRORS:
            certain = False
        if account_ref in self._locks.accounts:
            lock, readable = self._visible_lock(account_ref, history)
            certain = certain and readable
        stops = pending | dict(history.stops) if history else pending
        stop = _strongest([s for s in stops.values() if s.active(account_ref)])
        if lock is not None and (stop is None or LEVEL_RANK[lock.level] > stop.rank):
            return KillSwitchState(
                level=lock.level, since=lock.since, origin=_origin(lock.origin), reason=lock.reason[:REASON_MAX]
            )
        if stop is not None:
            command = stop.command
            return KillSwitchState(
                level=command.level, since=command.issued_at, origin=command.origin, reason=command.reason
            )
        if not certain or history is None:
            return None
        return KillSwitchState(level=KillSwitchLevel.NONE, since=history.last_rearm_at or self._started_at)

    def _visible_lock(self, account: str, history: _History | None) -> tuple[Lock | None, bool]:
        """Plus fort verrou du disque, verrous écartés encore inconnus du journal compris ; puis « tout a été lu »."""
        found: list[Lock] = []
        readable = True
        for _ in range(2):  # un verrou peut passer de sa place à l'écart, et en revenir, pendant la lecture
            try:
                current = self._locks.read(account)
                if current is not None:
                    found.append(current)
            except LockError:
                readable = False
            try:
                aside = [lock for _, lock in self._locks.set_aside(account)]
            except LockError:
                readable = False
            else:
                found += [lock for lock in aside if history is None or not _owners(history, account, lock)]
        return max(found, key=lambda lock: LEVEL_RANK[lock.level], default=None), readable

    # --- arrêt --------------------------------------------------------------------------------------------------------

    def engage(self, command: KillSwitchCommand) -> tuple[str, ...]:
        """Applique l'arrêt et rend ce qui a échoué (vide = tout est en place). Une commande déjà vue est sans effet."""
        stop = _Stop(command, _own_lock(command))
        with self._memory:
            known = command.command_id in self._seen
            if not known:
                self._seen.add(command.command_id)
                self._pending[command.command_id] = stop
        failures: list[str] = []
        if not known:
            accounts = command.account_refs or self._locks.accounts
            for account in accounts:
                if account not in self._locks.accounts:
                    failures.append(f"{account} : compte sans verrou connu sur ce poste")
                    continue
                with self._files:
                    self._raise_lock(account, stop.lock)  # un échec est repris, et rendu, par sync
            _log.warning("kill_switch_engaged", level=command.level.value, origin=command.origin.value)
        return (*failures, *self.sync())

    def trigger(
        self,
        *,
        origin: KillSwitchOrigin,
        cause: str,
        level: KillSwitchLevel,
        detail: str = "",
        account_refs: tuple[str, ...] = (),
    ) -> tuple[str, ...]:
        """Arrêt automatique, sans répétition : rien de nouveau tant que l'arrêt de même origine, cause et niveau est
        actif pour le compte. Toute autre cause ou tout autre niveau est un nouvel arrêt, à lever par son propre
        document. Ce module ne décide d'aucune cause : celles qui arrêtent relèvent du propriétaire."""
        if origin not in AUTOMATIC_ORIGINS:
            raise ValueError("cette origine n'est pas un déclencheur automatique")
        if CAUSE_PATTERN.fullmatch(cause) is None:
            raise ValueError("la cause est un code en majuscules, par exemple TERMINAL_LOST")
        tag = f"[{cause}]"
        with self._triggering:
            try:
                history = _fold(self._quick_journal.read())
            except JOURNAL_ERRORS:
                history = None  # la mémoire suffit à ne pas répéter ; dans le doute, un arrêt de plus
            same = [
                stop
                for stop in self._stops(history)
                if stop.command.origin is origin
                and stop.command.level is level
                and stop.command.reason.split(" ", 1)[0] == tag
            ]
            accounts = account_refs or self._locks.accounts
            missing = tuple(ref for ref in accounts if not any(stop.active(ref) for stop in same))
            if not missing and accounts:
                return self.sync()  # rien de nouveau à demander, mais dire ce qui n'est pas encore en place
            if not account_refs and missing == accounts:
                missing = ()  # « tous » reste « tous », compte ajouté plus tard compris
            command = KillSwitchCommand(
                command_id=uuid7(),
                issued_at=self._clock.now(),
                level=level,
                origin=origin,
                reason=f"{tag} {detail}"[:REASON_MAX],
                account_refs=missing,
            )
            return self.engage(command)

    def _raise_lock(self, account: str, lock: Lock) -> None:
        try:
            current = self._locks.read(account)
        except LockError:
            current = None  # illisible : seul le niveau le plus fort passera par-dessus
        if current is not None and LEVEL_RANK[current.level] >= LEVEL_RANK[lock.level]:
            return
        try:
            self._locks.engage(account, lock)
        except LockError as error:
            _log.error("kill_switch_lock_failed", account_ref=account, error=str(error))

    # --- remise en accord du journal et des verrous ------------------------------------------------------------------

    def sync(self) -> tuple[str, ...]:
        """Porte au journal les arrêts en attente, reprend les verrous du gardien, repose les verrous manquants et
        termine un réarmement interrompu. Rend ce qui a échoué ; à rappeler tant que ce n'est pas vide."""
        with self._syncing:
            try:
                self._journal_pending()
            except JOURNAL_ERRORS as error:
                _log.error("kill_switch_journal_unavailable", error=type(error).__name__)
                return (f"journal de l'arrêt d'urgence indisponible ({type(error).__name__})",)
            return self._sync_accounts()

    def _journal_pending(self) -> None:
        with self._memory:
            pending = list(self._pending.values())
        for stop in pending:
            self._journal_stop(stop)
        with self._memory:
            for stop in pending:
                self._pending.pop(stop.command.command_id, None)

    def _journal_stop(self, stop: _Stop, *, adopted_for: str | None = None) -> None:
        def build(records: Sequence[Record]) -> Mapping[str, Any]:
            history = _fold(records)
            if stop.command.command_id in history.stops:
                raise _AlreadyJournaledError
            if adopted_for is not None and _owners(history, adopted_for, stop.lock):
                raise _AlreadyJournaledError  # un autre processus (CLI) a repris ce verrou entre-temps
            return {
                "kind": ENGAGED,
                "at": self._clock.now().isoformat(),
                "command": stop.command.model_dump(mode="json"),
                "lock": _dump_lock(stop.lock),
            }

        try:
            self._journal.append(build)
        except _AlreadyJournaledError:
            return

    def _sync_accounts(self) -> tuple[str, ...]:
        failures: list[str] = []
        for account in self._locks.accounts:
            try:
                self._sync_account(account)
            except LockError as error:
                failures.append(f"{account} : {error}")
            except JOURNAL_ERRORS as error:
                failures.append(f"{account} : journal de l'arrêt d'urgence indisponible ({type(error).__name__})")
        if failures:
            _log.error("kill_switch_not_in_place", failures=len(failures))
        return tuple(failures)

    def _sync_account(self, account: str) -> None:
        for _ in range(SYNC_PASSES):
            adopted = self._absorb_set_aside(account)
            if not self._align(account) and not adopted:
                return
        raise LockError("verrou sans cesse modifié : accord avec le journal non obtenu")

    def _absorb_set_aside(self, account: str) -> bool:
        """Porte au journal les verrous écartés qu'il ne connaît pas, puis seulement les efface du disque."""
        adopted = False
        with self._files:
            aside = self._locks.set_aside(account)
        for token, lock in aside:
            if not _owners(self._history(), account, lock):
                if self._pending_owner(account, lock):
                    continue  # arrêt de ce service pas encore au journal : la prochaine synchronisation l'y portera
                self._adopt(account, lock)
                adopted = True
            with self._files:
                self._locks.forget(account, token)
        return adopted

    def _align(self, account: str) -> bool:
        """Met le verrou en accord avec les arrêts actifs ; vrai si quelque chose a changé."""
        history = self._history()
        with self._files:
            wanted = self._wanted(history, account)
            try:
                lock = self._locks.read(account)
            except LockError:
                if wanted is None or wanted.command.level is not KillSwitchLevel.CLOSE_ALL_AND_LOCK:
                    raise
                self._locks.engage(account, wanted.lock)
                return True
            if lock is None:
                if wanted is None:
                    return False
                self._locks.engage(account, wanted.lock)
                return True
            owners = _owners(history, account, lock)
            if owners:
                return self._align_known(account, lock, owners, wanted)
        if self._pending_owner(account, lock):
            return False
        self._adopt(account, lock)
        return True

    def _align_known(self, account: str, lock: Lock, owners: Sequence[_Stop], wanted: _Stop | None) -> bool:
        stale = not any(stop.active(account) for stop in owners)
        current = LEVEL_RANK[lock.level]
        if wanted is not None and (wanted.rank > current or (stale and wanted.rank == current)):
            self._locks.engage(account, wanted.lock)
            return True
        if not stale:
            return False
        self._locks.release(
            account,
            expected=lock,
            remaining=wanted.lock if wanted else None,
            authorization=owners[-1].lifted[account],
        )
        return True

    def _pending_owner(self, account: str, lock: Lock) -> bool:
        with self._memory:
            return any(stop.covers(account) and stop.lock == lock for stop in self._pending.values())

    def _wanted(self, history: _History, account: str) -> _Stop | None:
        return _strongest([s for s in self._stops(history) if s.active(account)])

    def _adopt(self, account: str, lock: Lock) -> None:
        """Verrou que ce service n'a pas posé (gardien, ou journal perdu) : il devient un arrêt du journal."""
        command = KillSwitchCommand(
            command_id=uuid7(),
            issued_at=self._clock.now(),
            level=lock.level,
            origin=_origin(lock.origin),
            reason=f"verrou trouvé sur le poste : {lock.reason}"[:REASON_MAX],
            account_refs=(account,),
        )
        self._journal_stop(_Stop(command, lock), adopted_for=account)
        with self._memory:
            self._seen.add(command.command_id)
        _log.warning("kill_switch_lock_adopted", account_ref=account, level=lock.level.value, origin=lock.origin)

    # --- réarmement ---------------------------------------------------------------------------------------------------

    def rearm(self, envelope: SignedEnvelope, public_keys: Mapping[str, Ed25519PublicKey]) -> tuple[str, ...]:
        """Lève l'arrêt visé par un document signé du propriétaire ; rend ce qui reste à finir côté verrous.

        Ordre : signature, dates, usage unique et cible, journal, puis verrou. Un arrêt du service entre les deux
        laisse le verrou en place ; ``sync`` termine, au vu du document déjà consommé."""
        now = self._clock.now()
        verified = verify_document(envelope, RearmDocument, public_keys, now=now)
        with self._syncing:
            self._journal_pending()
            self._journal.append(self._rearm_record(envelope, verified.document, verified.envelope_sha256, now))
            _log.warning("kill_switch_rearmed", accounts=len(verified.document.account_refs))
            return self._sync_accounts()

    @staticmethod
    def _rearm_record(
        envelope: SignedEnvelope, document: RearmDocument, envelope_sha256: str, now: datetime
    ) -> Callable[[Sequence[Record]], Mapping[str, Any]]:
        def build(records: Sequence[Record]) -> Mapping[str, Any]:
            history = _fold(records)
            if history.last_at is not None and now < history.last_at - CLOCK_TOLERANCE:
                raise ClockRegressionError("horloge antérieure au dernier enregistrement de l'arrêt d'urgence : refus")
            if history.used & {str(document.document_id), envelope_sha256}:
                raise RearmRefusedError("document de réarmement déjà utilisé")
            stop = history.stops.get(document.lock_command_id)
            if stop is None:
                raise RearmRefusedError("arrêt visé inconnu")
            if stop.command.level is not document.lock_level:
                raise RearmRefusedError("le niveau signé n'est pas celui de l'arrêt visé")
            if not all(stop.active(account) for account in document.account_refs):
                raise RearmRefusedError("l'arrêt visé n'est pas actif pour chaque compte nommé")
            return {
                "kind": REARMED,
                "at": now.isoformat(),
                "envelope_sha256": envelope_sha256,
                "envelope": envelope.model_dump(mode="json"),
            }

        return build


def _origin(value: str) -> KillSwitchOrigin:
    """Origine d'un verrou trouvé ; un texte inconnu vient d'un écrit hors du service : le gardien."""
    return KillSwitchOrigin(value) if value in KillSwitchOrigin else KillSwitchOrigin.GUARDIAN
