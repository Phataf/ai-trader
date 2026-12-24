"""Copie en base de l'arrêt d'urgence (préalable de l'ADR 0052). Tables de la migration 0001, en ajout seul.

L'arrêt vit dans le journal local et les verrous (``control.kill_switch``). Cette copie le **suit** :

- elle ne pose, ne lève ni n'abaisse aucun verrou. ``engage``, ``trigger``, ``sync`` et ``rearm`` ne l'appellent pas :
  une base lente ou absente ne retarde donc aucun arrêt. Le service l'appelle ensuite, et reprend au passage suivant ;
- aucune décision ne la lit : le contrôle lit le journal local. Elle sert à l'affichage et à la clé étrangère d'une
  fermeture ``KILL_SWITCH``.

Ce qu'elle écrit, en une seule transaction :

- **commandes** : chaque arrêt actif, tel quel. Le recopier ne fait rien ; le même identifiant avec un autre contenu est
  une anomalie, jamais corrigée, et rien n'est alors écrit ;
- **état** : une ligne pour le poste, au plus fort niveau de ses comptes, seulement quand il change. Une lecture
  incomplète n'écrit jamais ``NONE`` et n'abaisse jamais le niveau : elle ne peut que le relever.

L'état local se lit **sous** le verrou de la copie : deux services ne peuvent pas écrire une vue ancienne après une vue
plus récente. Rien n'est gardé en mémoire : une réponse perdue pendant la validation se rattrape au passage suivant.

``confirmed`` est la seule source prévue de ``kill_switch_command_id`` : l'arrêt « tout fermer » encore actif au journal
local, dont la copie relue en base est identique. Au moindre doute, il ne rend rien.

**Limite : un seul poste par base.** Les tables ne portent ni poste ni compte ; la dernière ligne d'un poste cacherait
l'arrêt d'un autre. **Lecteurs** : « aucun arrêt » ne vaut que si le service qui l'écrit est vivant et sain ; un service
dont ``copy`` rend une anomalie doit se déclarer dégradé.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, timedelta
from typing import Final, Protocol

import structlog
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import SQLAlchemyError

from traderia.control.kill_switch import JOURNAL_ERRORS, LEVEL_RANK
from traderia.core.contracts import KillSwitchCommand, KillSwitchState
from traderia.core.contracts.enums import KillSwitchLevel
from traderia.storage.db.records import ContractStore, RecordConflictError, payload_of
from traderia.storage.db.streams import advisory_key

DEFAULT_LOCK_TIMEOUT: Final = timedelta(seconds=1)
DEFAULT_STATEMENT_TIMEOUT: Final = timedelta(seconds=2)
COPY_LOCK_KEY: Final = advisory_key("tia.kill_switch_copy", "machine")

_LOCK: Final = text("SELECT pg_advisory_xact_lock(:k)")
_LAST: Final = text("SELECT level, since FROM tia.kill_switch_states ORDER BY state_seq DESC LIMIT 1")
_COPIED: Final = text("SELECT payload, payload_sha256 FROM tia.kill_switch_commands WHERE command_id = :id")

_log = structlog.get_logger(__name__)


class StopSource(Protocol):
    """L'arrêt d'urgence du poste, en lecture (``control.kill_switch.KillSwitch``)."""

    def state(self, account_ref: str) -> KillSwitchState | None: ...

    def active_stops(self, account_ref: str) -> tuple[KillSwitchCommand, ...]: ...


def state_to_write(read: Iterable[KillSwitchState | None], last: KillSwitchState | None) -> KillSwitchState | None:
    """Ligne d'état à ajouter, ou ``None``. ``read`` : l'état de chaque compte, ``None`` si la lecture est incomplète ;
    ``last`` : la dernière ligne écrite."""
    states = tuple(read)
    known = [state for state in states if state is not None]
    if not known:
        return None
    strongest = min(known, key=lambda state: (-LEVEL_RANK[state.level], state.since))  # à niveau égal, le plus ancien
    stopped = strongest.level is not KillSwitchLevel.NONE
    if len(known) < len(states):  # doute : relever seulement
        raised = stopped and (last is None or LEVEL_RANK[strongest.level] > LEVEL_RANK[last.level])
        return strongest if raised else None
    if last is None or strongest.level is not last.level or (stopped and strongest.since != last.since):
        return strongest
    return None


class KillSwitchCopy:
    """``engine`` : connecté sous ``tia_control``. ``accounts`` : tous les comptes du poste."""

    def __init__(
        self,
        engine: Engine,
        stops: StopSource,
        accounts: tuple[str, ...],
        *,
        lock_timeout: timedelta = DEFAULT_LOCK_TIMEOUT,
        statement_timeout: timedelta = DEFAULT_STATEMENT_TIMEOUT,
    ) -> None:
        if not accounts:
            raise ValueError("la copie de l'arrêt d'urgence porte sur au moins un compte")
        self._engine = engine
        self._store = ContractStore(engine)
        self._stops = stops
        self._accounts = accounts
        self._limits = tuple(
            text(f"SET LOCAL {name} = {_milliseconds(delay)}")
            for name, delay in (("lock_timeout", lock_timeout), ("statement_timeout", statement_timeout))
        )

    def copy(self) -> tuple[str, ...]:
        """Met la base en accord avec l'arrêt local ; rend ce qui a échoué (vide = copie à jour). Ne lève pas."""
        failures: list[str] = []
        try:
            with self._engine.begin() as connection:
                self._limit(connection)
                connection.execute(_LOCK, {"k": COPY_LOCK_KEY})
                states = tuple(self._stops.state(account) for account in self._accounts)
                if None in states:
                    failures.append("arrêt d'urgence illisible : aucun niveau copié sur ce doute")
                try:
                    commands = self._active()
                except JOURNAL_ERRORS as error:
                    commands = ()
                    failures.append(f"journal de l'arrêt d'urgence indisponible ({type(error).__name__})")
                for command in commands:
                    self._store.put(command, connection=connection)
                wanted = state_to_write(states, _last(connection))
                if wanted is not None:
                    self._store.put(wanted, connection=connection)
        except RecordConflictError:
            _log.critical("kill_switch_copy_conflict")
            return (*failures, "copie de l'arrêt d'urgence : un arrêt déjà en base porte un autre contenu")
        except SQLAlchemyError as error:  # jamais le texte de la base
            _log.error("kill_switch_copy_failed", error_type=type(error).__name__)
            return (*failures, f"copie de l'arrêt d'urgence non écrite ({type(error).__name__})")
        if failures:
            _log.error("kill_switch_copy_incomplete", failures=len(failures))
        return tuple(failures)

    def confirmed(self, account_ref: str) -> KillSwitchCommand | None:
        """L'arrêt « tout fermer » actif de ce compte dont la copie relue en base est identique, le plus ancien
        d'abord ; ``None`` sinon, et au moindre doute."""
        if account_ref not in self._accounts:
            return None
        try:
            closing = [
                stop
                for stop in self._stops.active_stops(account_ref)
                if stop.level is KillSwitchLevel.CLOSE_ALL_AND_LOCK
            ]
            with self._engine.begin() as connection:
                self._limit(connection)
                for stop in sorted(closing, key=lambda stop: stop.issued_at):
                    row = connection.execute(_COPIED, {"id": stop.command_id}).one_or_none()
                    if row is not None and (row.payload, row.payload_sha256) == payload_of(stop):
                        return stop
        except (*JOURNAL_ERRORS, SQLAlchemyError) as error:
            _log.error("kill_switch_copy_not_confirmed", error_type=type(error).__name__)
        return None

    def _active(self) -> tuple[KillSwitchCommand, ...]:
        found = {stop.command_id: stop for account in self._accounts for stop in self._stops.active_stops(account)}
        return tuple(found.values())

    def _limit(self, connection: Connection) -> None:
        for limit in self._limits:
            connection.execute(limit)


def _last(connection: Connection) -> KillSwitchState | None:
    """Dernière ligne écrite, ramenée en UTC : la liaison rend l'heure dans le fuseau du serveur. Un niveau inconnu du
    contrat ne vaut pas une ligne : l'état est alors réécrit."""
    row = connection.execute(_LAST).one_or_none()
    if row is None or row.level not in KillSwitchLevel:
        return None
    return KillSwitchState(level=KillSwitchLevel(row.level), since=row.since.astimezone(UTC))


def _milliseconds(delay: timedelta) -> int:
    value = int(delay.total_seconds() * 1000)
    if value < 1:
        raise ValueError("délai d'au moins une milliseconde")
    return value


__all__ = ["COPY_LOCK_KEY", "KillSwitchCopy", "StopSource", "state_to_write"]
