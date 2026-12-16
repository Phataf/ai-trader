"""Lectures enregistrées avant d'être jugées, blocage qui survit à un arrêt (blocage durable v2.1, § 2, 3, 5 et 6).

La preuve n'est pas le verrou, c'est la lecture qui l'a causé. Le connecteur publie chaque état lu avec un numéro
croissant ; le contrôle les traite toutes, dans l'ordre, et écrit son état avec le numéro traité, tout ou rien. Un arrêt
ne perd donc rien : au redémarrage, les lectures non traitées sont rejugées.

- **Trou de preuve** : un numéro manquant, ou un silence de plus de 60 s entre deux lectures alors qu'une position ou un
  ordre en attente existait à l'un des bords, ou que le nombre de transactions a changé, pose un ``EVIDENCE_MISSING``
  durable. **Rien ici ne le lève** : sa levée demande une preuve reconstruite (``gap_proof``) et une décision signée
  distincte, objet d'un texte séparé, non accordé (D6).
- **Porte des entrées** : lecture récente (15 s) et traitée, aucun trou, aucun verrou de perte (registre ou mémoire),
  identité et provenance conformes, horloge au-delà de la dernière lecture. **Aucune sortie ne lit cette porte.**
- **Lecture en retard** : jugée à l'heure de sa lecture ; elle met à jour le registre sans autoriser une entrée.
  Seule la dernière, récente, le peut.
- **Ménage** : seulement les lectures traitées, jamais celles qui ont posé un verrou ou un ``EVIDENCE_MISSING``, ni
  celles qui bordent un trou. Le côté connecteur n'a aucun moyen d'effacer.

Ports en mémoire seulement : les verrous de base, les droits et le « tout ou rien » se prouveront sur PostgreSQL, en CI,
avec la migration, non écrite. Les 15 s, 60 s et 24 h sont des valeurs provisoires, à mesurer en démo.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Final, Protocol

from traderia.core.contracts.enums import DataOrigin
from traderia.core.ports import Clock

RECENT_READING: Final = timedelta(seconds=15)
MAX_SILENCE: Final = timedelta(seconds=60)
MAX_UNPROCESSED_AGE: Final = timedelta(hours=24)
STALL_ALERT_AFTER: Final = timedelta(seconds=60)
ATTEMPTS_BEFORE_ALERT: Final = 2


class BlockKind(StrEnum):
    EVIDENCE_MISSING = "EVIDENCE_MISSING"
    LOSS_LOCK = "LOSS_LOCK"


class EntryRefusal(StrEnum):
    READINGS_BEHIND = "READINGS_BEHIND"
    EVIDENCE_MISSING = "EVIDENCE_MISSING"
    LOSS_LOCK = "LOSS_LOCK"
    IDENTITY_MISMATCH = "IDENTITY_MISMATCH"
    CLOCK_BEHIND = "CLOCK_BEHIND"


class JournalFullError(RuntimeError):
    """24 heures de lectures non traitées : le connecteur cesse de publier et alerte ; rien n'est effacé."""


class JournalUnavailableError(RuntimeError):
    """La base n'a pas pu écrire : rien n'est écrit, aucune entrée."""


class ControllerBusyError(RuntimeError):
    """Un autre programme de contrôle tient déjà ce compte : le second ne démarre pas."""


class ReadingEvaluationError(Exception):
    """Une lecture n'a pas pu être jugée : elle reste non traitée, jamais sautée."""


@dataclass(frozen=True, slots=True)
class ReadingIdentity:
    """Session vérifiée du connecteur, machine (identifiant opaque), compte et serveur."""

    session_epoch: int
    machine_ref: str
    account_ref: str
    server: str


@dataclass(frozen=True, slots=True)
class ReadingDraft:
    """État lu par le connecteur, avant son numéro. ``account_ref`` : le compte dont le connecteur a la charge ;
    ``identity`` : ce que la lecture a constaté. ``payload`` : la photographie (compte, positions, ordres en attente lus
    en premier, prix), jugée par le contrôle à l'heure de la lecture."""

    account_ref: str
    identity: ReadingIdentity
    data_origin: DataOrigin
    pass_started_at: datetime
    pass_ended_at: datetime
    open_positions: int
    resting_orders: int
    deals_count: int
    payload: object = None


@dataclass(frozen=True, slots=True)
class BrokerStateReading:
    reading_seq: int
    body: ReadingDraft

    @property
    def exposed(self) -> bool:
        """Une perte peut naître : une position ou un ordre en attente existe."""
        return self.body.open_positions > 0 or self.body.resting_orders > 0


@dataclass(frozen=True, slots=True)
class DurableBlock:
    kind: BlockKind
    account_ref: str
    first_seq: int
    last_seq: int
    posed_at: datetime  # heure de la lecture qui l'a posé
    reason: str


@dataclass(frozen=True, slots=True)
class Evaluation:
    state: object
    loss_lock: bool


class ConnectorPort(Protocol):
    """Ce que le connecteur peut faire : publier. Ni effacer, ni marquer traité, ni lever."""

    def publish(self, draft: ReadingDraft) -> BrokerStateReading: ...


@dataclass
class _Account:
    next_seq: int = 1
    readings: dict[int, BrokerStateReading] = field(default_factory=dict)
    processed_seq: int = 0
    last_processed: BrokerStateReading | None = None
    state: object = None
    blocks: list[DurableBlock] = field(default_factory=list)
    keep: set[int] = field(default_factory=set)
    controller: str | None = None
    fail_next_commit: bool = False


class InMemoryReadingJournal:
    """Port en mémoire du journal des lectures. En base : une fonction donne le numéro, une autre fait le ménage ; aucun
    rôle n'a ``DELETE`` sur la table."""

    def __init__(self) -> None:
        self._accounts: dict[str, _Account] = {}

    def _get(self, account_ref: str) -> _Account:
        return self._accounts.setdefault(account_ref, _Account())

    # --- côté connecteur -----------------------------------------------------------------------------------------

    def connector_port(self) -> ConnectorPort:
        return _Connector(self)

    def publish(self, draft: ReadingDraft) -> BrokerStateReading:
        account = self._get(draft.account_ref)
        pending = [r for seq, r in sorted(account.readings.items()) if seq > account.processed_seq]
        if pending and draft.pass_started_at - pending[0].body.pass_ended_at > MAX_UNPROCESSED_AGE:
            raise JournalFullError(f"{draft.account_ref} : 24 h de lectures non traitées")
        reading = BrokerStateReading(reading_seq=account.next_seq, body=draft)
        account.readings[reading.reading_seq] = reading
        account.next_seq += 1
        return reading

    def lose_next_sequence(self, account_ref: str) -> None:
        """Panne simulée : un numéro consommé sans ligne (une séquence PostgreSQL peut en laisser)."""
        self._get(account_ref).next_seq += 1

    # --- côté contrôle -------------------------------------------------------------------------------------------

    def unprocessed(self, account_ref: str) -> tuple[BrokerStateReading, ...]:
        account = self._get(account_ref)
        return tuple(r for seq, r in sorted(account.readings.items()) if seq > account.processed_seq)

    def last_published(self, account_ref: str) -> BrokerStateReading | None:
        account = self._get(account_ref)
        candidates = [*account.readings.values(), *([account.last_processed] if account.last_processed else [])]
        return max(candidates, key=lambda reading: reading.reading_seq, default=None)

    def last_processed(self, account_ref: str) -> BrokerStateReading | None:
        return self._get(account_ref).last_processed

    def processed_seq(self, account_ref: str) -> int:
        return self._get(account_ref).processed_seq

    def state(self, account_ref: str) -> object:
        return self._get(account_ref).state

    def blocks(self, account_ref: str) -> tuple[DurableBlock, ...]:
        return tuple(self._get(account_ref).blocks)

    def stored(self, account_ref: str) -> tuple[BrokerStateReading, ...]:
        return tuple(r for _, r in sorted(self._get(account_ref).readings.items()))

    def fail_next_commit(self, account_ref: str) -> None:
        """Panne simulée : la prochaine écriture échoue, sans rien écrire."""
        self._get(account_ref).fail_next_commit = True

    def commit(
        self,
        account_ref: str,
        reading: BrokerStateReading,
        *,
        state: object,
        blocks: tuple[DurableBlock, ...],
        keep: frozenset[int],
    ) -> None:
        """Écrit ensemble, tout ou rien : numéro traité, état du registre, blocages et lectures à garder."""
        account = self._get(account_ref)
        if reading.reading_seq <= account.processed_seq:
            raise ValueError(f"lecture {reading.reading_seq} hors d'ordre : {account.processed_seq} déjà traitée")
        if account.fail_next_commit:
            account.fail_next_commit = False
            raise JournalUnavailableError(f"{account_ref} : écriture impossible")
        account.processed_seq = reading.reading_seq
        account.last_processed = reading
        account.state = state
        account.blocks.extend(blocks)
        account.keep.update(keep)

    def purge(self, account_ref: str) -> int:
        """Ménage : seulement les lectures traitées, sauf celles qui portent une preuve."""
        account = self._get(account_ref)
        doomed = [seq for seq in account.readings if seq <= account.processed_seq and seq not in account.keep]
        for seq in doomed:
            del account.readings[seq]
        return len(doomed)

    def claim_controller(self, account_ref: str, controller_id: str) -> bool:
        account = self._get(account_ref)
        if account.controller not in (None, controller_id):
            return False
        account.controller = controller_id
        return True


@dataclass(frozen=True, slots=True)
class _Connector:
    _journal: InMemoryReadingJournal

    def publish(self, draft: ReadingDraft) -> BrokerStateReading:
        return self._journal.publish(draft)


# --- Traitement -------------------------------------------------------------------------------------------------------


def _evidence_blocks(
    account_ref: str, previous: BrokerStateReading | None, processed_seq: int, reading: BrokerStateReading
) -> tuple[list[DurableBlock], set[int]]:
    blocks: list[DurableBlock] = []
    keep: set[int] = set()
    at = reading.body.pass_ended_at
    if reading.reading_seq > processed_seq + 1:
        blocks.append(
            DurableBlock(
                kind=BlockKind.EVIDENCE_MISSING,
                account_ref=account_ref,
                first_seq=processed_seq + 1,
                last_seq=reading.reading_seq - 1,
                posed_at=at,
                reason="numéro manquant",
            )
        )
        keep.add(reading.reading_seq)
        if previous is not None:
            keep.add(previous.reading_seq)
    if previous is not None and reading.body.pass_started_at - previous.body.pass_ended_at > MAX_SILENCE:
        moved = reading.body.deals_count != previous.body.deals_count
        if previous.exposed or reading.exposed or moved:
            blocks.append(
                DurableBlock(
                    kind=BlockKind.EVIDENCE_MISSING,
                    account_ref=account_ref,
                    first_seq=previous.reading_seq,
                    last_seq=reading.reading_seq,
                    posed_at=at,
                    reason="silence de plus de 60 s avec une perte possible",
                )
            )
            keep.update({previous.reading_seq, reading.reading_seq})
    return blocks, keep


@dataclass
class ReadingProcessor:
    """Traite les lectures non traitées d'un compte, dans l'ordre. Une erreur arrête le passage : la lecture reste non
    traitée, jamais sautée ; après deux essais, une alerte, une seule."""

    journal: InMemoryReadingJournal
    account_ref: str
    evaluate: Callable[[BrokerStateReading, object], Evaluation]
    alerts: list[str] = field(default_factory=list)
    memory_lock: bool = False
    _failures: dict[int, int] = field(default_factory=dict)

    def run_once(self) -> int:
        """Traite ce qui peut l'être ; rend le nombre de lectures traitées."""
        done = 0
        for reading in self.journal.unprocessed(self.account_ref):
            previous = self.journal.last_processed(self.account_ref)
            processed_seq = self.journal.processed_seq(self.account_ref)
            blocks, keep = _evidence_blocks(self.account_ref, previous, processed_seq, reading)
            try:
                evaluation = self.evaluate(reading, self.journal.state(self.account_ref))
            except ReadingEvaluationError:
                self._failed(reading.reading_seq)
                return done
            if evaluation.loss_lock:
                self.memory_lock = True
                blocks.append(
                    DurableBlock(
                        kind=BlockKind.LOSS_LOCK,
                        account_ref=self.account_ref,
                        first_seq=reading.reading_seq,
                        last_seq=reading.reading_seq,
                        posed_at=reading.body.pass_ended_at,
                        reason="verrou de perte",
                    )
                )
                keep.add(reading.reading_seq)
            self.journal.commit(
                self.account_ref, reading, state=evaluation.state, blocks=tuple(blocks), keep=frozenset(keep)
            )
            self._failures.pop(reading.reading_seq, None)
            done += 1
        return done

    def _failed(self, seq: int) -> None:
        count = self._failures.get(seq, 0) + 1
        self._failures[seq] = count
        if count == ATTEMPTS_BEFORE_ALERT:
            self.alerts.append(f"READING_FAILING:{seq}")


def entry_gate(
    journal: InMemoryReadingJournal,
    account_ref: str,
    *,
    now: datetime,
    expected: ReadingIdentity,
    origin: DataOrigin,
    memory_lock: bool,
) -> tuple[EntryRefusal, ...]:
    """Conditions d'une entrée (§ 3). Vide : permise. Aucune sortie ne lit cette porte."""
    last = journal.last_published(account_ref)
    if last is None:
        return (EntryRefusal.READINGS_BEHIND,)
    refusals: list[EntryRefusal] = []
    if now - last.body.pass_ended_at > RECENT_READING or journal.processed_seq(account_ref) < last.reading_seq:
        refusals.append(EntryRefusal.READINGS_BEHIND)
    kinds = {block.kind for block in journal.blocks(account_ref)}
    if BlockKind.EVIDENCE_MISSING in kinds:
        refusals.append(EntryRefusal.EVIDENCE_MISSING)
    if BlockKind.LOSS_LOCK in kinds or memory_lock:
        refusals.append(EntryRefusal.LOSS_LOCK)
    if last.body.identity != expected or last.body.data_origin is not origin:
        refusals.append(EntryRefusal.IDENTITY_MISMATCH)
    if now < last.body.pass_ended_at:
        refusals.append(EntryRefusal.CLOCK_BEHIND)
    return tuple(refusals)


@dataclass
class ControlLoop:
    """Une boucle par compte (§ 6) : rattraper les lectures, puis, s'il n'en reste aucune et qu'une intention attend, un
    jugement, un seul. Les sorties tournent ailleurs et n'attendent jamais cette boucle."""

    journal: InMemoryReadingJournal
    processor: ReadingProcessor
    clock: Clock
    controller_id: str
    expected: ReadingIdentity
    origin: DataOrigin
    alerts: list[str] = field(default_factory=list)
    _last_progress: datetime | None = None
    _stall_alerted: bool = False

    def start(self) -> None:
        if not self.journal.claim_controller(self.processor.account_ref, self.controller_id):
            raise ControllerBusyError(f"{self.processor.account_ref} : un autre contrôle tient le compte")
        self._last_progress = self.clock.now()

    def tick(self, intent: Callable[[tuple[EntryRefusal, ...]], None] | None = None) -> None:
        if self._last_progress is None:
            raise ControllerBusyError("boucle non démarrée")
        now = self.clock.now()
        if self.processor.run_once() > 0:
            self._last_progress = now
            self._stall_alerted = False
        elif now - self._last_progress > STALL_ALERT_AFTER and not self._stall_alerted:
            self.alerts.append("NO_READING_PROCESSED_60S")
            self._stall_alerted = True
        if intent is None or self.journal.unprocessed(self.processor.account_ref):
            return
        intent(
            entry_gate(
                self.journal,
                self.processor.account_ref,
                now=now,
                expected=self.expected,
                origin=self.origin,
                memory_lock=self.processor.memory_lock,
            )
        )
