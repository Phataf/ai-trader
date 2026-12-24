"""Faits de contrôle pour le service de contrôle : implémentation de ``ControlFactsPort`` (ADR 0044, PR-A1).

Le lecteur lit, pour une intention, quatre sources déjà ouvertes et remises par la racine :

- le mandat en vigueur qui cite le compte, avec l'empreinte de son enveloppe, dans une seule lecture du registre
  (``DocumentRegistry.in_force_entries``). Le choix du mandat d'un compte reste la règle du contrôle
  (``traderia.control.boundaries.mandate_for_account``) : aucun mandat, ou plusieurs, donnent ``None`` ;
- les propriétaires des commandes signées du compte (``PgRegisterStore.command_owners``) ;
- l'état de l'arrêt d'urgence du compte (``KillSwitch.state``), avec l'heure de **sa** lecture, prise sur l'horloge
  injectée juste après elle. « Ne sait pas répondre » reste ``None`` dans la lecture, jamais « aucun arrêt » ;
- les intentions du compte depuis ``since`` et celles qu'une commande a consommées (``ContractStore.intent_history``).
  ``since`` vaut l'heure de la lecture moins la fenêtre des doublons de la politique de conformité, lue dans l'objet
  ``JudgeSettings`` du juge lui-même : la composition remet le même objet aux deux, et la fenêtre de la lecture ne
  peut pas différer de celle de la règle. Aucune fenêtre n'est écrite ici.

Il ne décide rien :

- une lecture qui échoue (``ChainIntegrityError``, ``OSError``) rend ``None`` pour le fait qu'elle porte, jamais une
  valeur par défaut ; les autres faits restent lus. Le journal ``runtime.control_read_failed`` ne porte que le nom du
  fait et le type de l'erreur ;
- toute autre exception remonte : le service la tient pour une lecture en échec du tout (``READ_FAILED``), jamais
  pour un refus de risque.

Faits du registre d'un compte (``RegisterFactsReader``, sans intention) : le dernier mandat signé qui cite le compte,
même expiré (``DocumentRegistry.last_signed_entries``, puis la règle
``traderia.control_service.mandate_facts.register_mandate_for_account`` : un seul, sinon ``None``), et les
propriétaires des commandes. ``mandate_expired`` vient de la règle ; sans mandat, il vaut ``False`` et la mise à jour
s'arrête avant de le lire (``MANDATE_MISSING``).

L'intégrité, le calendrier et les mesures viennent de producteurs facultatifs, remis par la racine. Aujourd'hui, seuls
ceux d'une base ``SIMULATION`` existent (``simulated_facts``) ; sans producteur, le fait vaut ``None``. De même pour les
entrées sans issue (journal durable des commandes, ``JournalEntriesReader``) et les sorties dues (carnet des sorties,
``ExitRecovery``). Chacun de ces ``None`` refuse toute entrée dans ``control`` ; les sorties ne lisent pas ce port.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Protocol
from uuid import UUID

from traderia.control.boundaries import mandate_for_account
from traderia.control.compliance.assemble import IntentHistory
from traderia.control.registry import LastSigned, RegistryEntry
from traderia.control.risk.assemble import (
    CalendarReading,
    ExitsDue,
    IntegrityReading,
    KillSwitchReading,
    MandateReading,
    SymbolMeasures,
    UnsettledEntries,
)
from traderia.control_service.judge import JudgeSettings
from traderia.control_service.mandate_facts import register_mandate_for_account
from traderia.control_service.ports import ControlFacts, RegisterFacts
from traderia.core.contracts import KillSwitchState, Mandate, TradeIntent
from traderia.core.ports import Clock
from traderia.observability.logging import get_logger
from traderia.storage.chained_log import ChainIntegrityError
from traderia.storage.db.records import IntentRecords

_log = get_logger(__name__)

_READ_ERRORS: tuple[type[Exception], ...] = (ChainIntegrityError, OSError)


class MandateEntries(Protocol):
    def in_force_entries(self, now: datetime) -> list[RegistryEntry[Mandate]]: ...


class LastSignedMandates(Protocol):
    def last_signed_entries(self, now: datetime) -> list[LastSigned[Mandate]]: ...


class CommandOwners(Protocol):
    def command_owners(self, account_ref: str) -> Mapping[UUID, str]: ...


class KillSwitchStates(Protocol):
    def state(self, account_ref: str) -> KillSwitchState | None: ...


class IntentRecordsSource(Protocol):
    def intent_history(self, account_ref: str, *, since: datetime, now: datetime) -> IntentRecords: ...


class IntegritySource(Protocol):
    def reading(self) -> IntegrityReading | None: ...


class CalendarSource(Protocol):
    def reading(self) -> CalendarReading | None: ...


class MeasuresSource(Protocol):
    def measures(self, account_ref: str, symbols: frozenset[str]) -> Mapping[str, SymbolMeasures] | None: ...


class UnsettledSource(Protocol):
    def unsettled_entries(self, account_ref: str, *, as_of: datetime) -> UnsettledEntries | None: ...


class ExitsDueSource(Protocol):
    def exits_due(self, account_ref: str, *, as_of: datetime) -> ExitsDue | None: ...


def _read[T](fact: str, reading: Callable[[], T]) -> T | None:
    try:
        return reading()
    except _READ_ERRORS as error:
        _log.warning("runtime.control_read_failed", fact=fact, error_type=type(error).__name__)
        return None


def _measures(
    source: MeasuresSource | None, account_ref: str, symbols: frozenset[str]
) -> Mapping[str, SymbolMeasures] | None:
    return _read("measures", lambda: source.measures(account_ref, symbols)) if source is not None else None


class ControlFactsReader:
    """Implémente ``ControlFactsPort`` (typage structurel). Aucun état entre deux lectures."""

    def __init__(
        self,
        *,
        mandates: MandateEntries,
        owners: CommandOwners,
        kill_switch: KillSwitchStates,
        history: IntentRecordsSource,
        settings: JudgeSettings,
        clock: Clock,
        integrity: IntegritySource | None = None,
        calendar: CalendarSource | None = None,
        measures: MeasuresSource | None = None,
        unsettled: UnsettledSource | None = None,
        exits: ExitsDueSource | None = None,
    ) -> None:
        self._unsettled = unsettled
        self._exits = exits
        self._mandates = mandates
        self._owners = owners
        self._kill_switch = kill_switch
        self._history = history
        self._settings = settings
        self._clock = clock
        self._integrity = integrity
        self._calendar = calendar
        self._measures = measures

    def _mandate(self, account_ref: str) -> MandateReading | None:
        entries = _read("mandates", lambda: self._mandates.in_force_entries(self._clock.now()))
        if entries is None:
            return None
        chosen = mandate_for_account((entry.document for entry in entries), account_ref)
        if chosen is None:
            return None
        sha256 = next(entry.envelope_sha256 for entry in entries if entry.document is chosen)
        return MandateReading(mandate=chosen, sha256=sha256)

    def _kill_switch_reading(self, account_ref: str) -> KillSwitchReading | None:
        found = _read("kill_switch", lambda: (self._kill_switch.state(account_ref),))
        if found is None:
            return None
        return KillSwitchReading(account_ref=account_ref, state=found[0], read_at=self._clock.now())

    def _intent_history(self, account_ref: str) -> IntentHistory | None:
        now = self._clock.now()
        since = now - timedelta(seconds=self._settings.policy.duplicate_intent_window_seconds)
        records = _read("history", lambda: self._history.intent_history(account_ref, since=since, now=now))
        if records is None:
            return None
        return IntentHistory(since=since, intents=records.intents, commanded=records.commanded)

    def control_facts(self, intent: TradeIntent, symbols: frozenset[str]) -> ControlFacts:
        account_ref = intent.account_ref
        mandate = self._mandate(account_ref)
        owners = _read("owners", lambda: self._owners.command_owners(account_ref))
        kill_switch = self._kill_switch_reading(account_ref)
        history = self._intent_history(account_ref)
        return ControlFacts(
            mandate=mandate,
            command_owners=dict(owners) if owners is not None else None,
            kill_switch=kill_switch,
            integrity=self._integrity.reading() if self._integrity is not None else None,
            calendar=self._calendar.reading() if self._calendar is not None else None,
            measures=_measures(self._measures, account_ref, symbols),
            history=history,
        )

    def unsettled_entries(self, account_ref: str, *, as_of: datetime) -> UnsettledEntries | None:
        """Sans source : ``None``, qui refuse toute entrée (``READ_FAILED``), jamais « aucune entrée »."""
        return None if self._unsettled is None else self._unsettled.unsettled_entries(account_ref, as_of=as_of)

    def exits_due(self, account_ref: str, *, as_of: datetime) -> ExitsDue | None:
        """Sans source : ``None``, qui refuse toute entrée (``READ_FAILED``), jamais « aucune sortie »."""
        return None if self._exits is None else self._exits.exits_due(account_ref, as_of=as_of)


class RegisterFactsReader:
    """Implémente ``RegisterFactsPort`` (typage structurel). Aucun état entre deux lectures."""

    def __init__(
        self,
        *,
        mandates: LastSignedMandates,
        owners: CommandOwners,
        clock: Clock,
        measures: MeasuresSource | None = None,
    ) -> None:
        self._mandates = mandates
        self._owners = owners
        self._clock = clock
        self._measures = measures

    def register_facts(self, account_ref: str, symbols: frozenset[str]) -> RegisterFacts:
        signed = _read("mandates", lambda: self._mandates.last_signed_entries(self._clock.now()))
        chosen = register_mandate_for_account(signed, account_ref) if signed is not None else None
        owners = _read("owners", lambda: self._owners.command_owners(account_ref))
        return RegisterFacts(
            mandate=chosen.mandate if chosen is not None else None,
            command_owners=dict(owners) if owners is not None else None,
            measures=_measures(self._measures, account_ref, symbols),
            mandate_expired=chosen.expired if chosen is not None else False,
        )
