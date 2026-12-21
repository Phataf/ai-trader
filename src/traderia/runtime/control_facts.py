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

Faits sans producteur sur ``main`` : l'intégrité, le calendrier et les mesures valent ``None``. Les entrées sans
issue attendent le journal durable des commandes (PR-B), les sorties dues le journal des sorties (PR-A2) : elles
valent ``None`` jusque-là. Chacun de ces ``None`` refuse toute entrée dans ``control`` ; les sorties ne lisent pas
ce port.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Protocol
from uuid import UUID

from traderia.control.boundaries import mandate_for_account
from traderia.control.compliance.assemble import IntentHistory
from traderia.control.registry import RegistryEntry
from traderia.control.risk.assemble import ExitsDue, KillSwitchReading, MandateReading, UnsettledEntries
from traderia.control_service.judge import JudgeSettings
from traderia.control_service.ports import ControlFacts
from traderia.core.contracts import KillSwitchState, Mandate, TradeIntent
from traderia.core.ports import Clock
from traderia.observability.logging import get_logger
from traderia.storage.chained_log import ChainIntegrityError
from traderia.storage.db.records import IntentRecords

_log = get_logger(__name__)

_READ_ERRORS: tuple[type[Exception], ...] = (ChainIntegrityError, OSError)


class MandateEntries(Protocol):
    def in_force_entries(self, now: datetime) -> list[RegistryEntry[Mandate]]: ...


class CommandOwners(Protocol):
    def command_owners(self, account_ref: str) -> Mapping[UUID, str]: ...


class KillSwitchStates(Protocol):
    def state(self, account_ref: str) -> KillSwitchState | None: ...


class IntentRecordsSource(Protocol):
    def intent_history(self, account_ref: str, *, since: datetime, now: datetime) -> IntentRecords: ...


def _read[T](fact: str, reading: Callable[[], T]) -> T | None:
    try:
        return reading()
    except _READ_ERRORS as error:
        _log.warning("runtime.control_read_failed", fact=fact, error_type=type(error).__name__)
        return None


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
    ) -> None:
        self._mandates = mandates
        self._owners = owners
        self._kill_switch = kill_switch
        self._history = history
        self._settings = settings
        self._clock = clock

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
            integrity=None,
            calendar=None,
            measures=None,
            history=history,
        )

    def unsettled_entries(self, account_ref: str, *, as_of: datetime) -> UnsettledEntries | None:
        """Aucun adaptateur avant le journal durable des commandes (PR-B) : ``None``, qui refuse toute entrée
        (``READ_FAILED``), jamais « aucune entrée »."""
        return None

    def exits_due(self, account_ref: str, *, as_of: datetime) -> ExitsDue | None:
        """Aucun adaptateur avant le journal des sorties (PR-A2) : ``None``, qui refuse toute entrée (``READ_FAILED``),
        jamais « aucune sortie »."""
        return None
