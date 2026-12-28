"""Copie en base de l'arrêt d'urgence (préalable de l'ADR 0052). Tables de la migration 0001, en ajout seul.

L'arrêt vit dans le journal local et les verrous (``control.kill_switch``). Cette copie le **suit** :

- elle ne pose, ne lève ni n'abaisse aucun verrou. ``engage``, ``trigger``, ``sync`` et ``rearm`` ne l'appellent pas :
  une base lente ou absente ne retarde donc aucun arrêt. Le service l'appelle ensuite, et reprend au passage suivant ;
- aucune décision ne la lit : le contrôle lit le journal local. Elle sert à l'affichage et à la clé étrangère d'une
  fermeture ``KILL_SWITCH``.

Ce qu'elle écrit, dans cet ordre :

- **commandes** : chaque arrêt actif, tel quel, « tout fermer » d'abord. Le recopier ne fait rien ; le même identifiant
  avec un autre contenu est une anomalie, jamais corrigée. Les autres arrêts se copient quand même : une pause en
  anomalie n'empêche pas de citer un arrêt « tout fermer ». L'état, lui, n'est alors pas écrit ;
- **état** : une ligne pour le poste, au plus fort niveau de ses comptes, seulement quand il change. Une lecture
  incomplète n'écrit jamais ``NONE`` et n'abaisse jamais le niveau : elle ne peut que le relever.

**Un programme figé ne retient aucune fermeture d'un autre.** Une fermeture ``KILL_SWITCH`` n'exige que la **commande**
copiée. Chacune s'écrit donc seule, avant tout verrou, en une instruction que la base valide elle-même : tous les
services copient la même, et aucun ne la retient pour les autres. L'état affiché vient ensuite, sous le verrou de la
copie ; un service figé là ne retarde que l'affichage, et la base coupe sa connexion au bout de ``idle_timeout``. Un
rôle qui ne peut pas écrire l'état n'écrit pas de commande non plus.

L'état local se lit **sous** le verrou de la copie : deux services ne peuvent pas écrire une vue ancienne après une vue
plus récente. Rien n'est gardé en mémoire : une réponse perdue pendant la validation se rattrape au passage suivant.

**Délais.** ``statement_timeout`` borne les lectures et l'état. L'écriture d'une commande garde celui de sa connexion,
et son attente d'un verrou est bornée dans l'instruction même.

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
from traderia.storage.db.records import ContractStore, payload_of
from traderia.storage.db.streams import advisory_key

DEFAULT_LOCK_TIMEOUT: Final = timedelta(seconds=1)
DEFAULT_STATEMENT_TIMEOUT: Final = timedelta(seconds=2)
DEFAULT_IDLE_TIMEOUT: Final = timedelta(seconds=5)  # une transaction ouverte sans rien demander à la base
COPY_LOCK_KEY: Final = advisory_key("tia.kill_switch_copy", "machine")

_LOCK: Final = text("SELECT pg_advisory_xact_lock(:k)")
_LAST: Final = text("SELECT level, since FROM tia.kill_switch_states ORDER BY state_seq DESC LIMIT 1")
_COPIED: Final = text("SELECT payload, payload_sha256 FROM tia.kill_switch_commands WHERE command_id = :id")
_MAY_WRITE: Final = text("SELECT has_table_privilege('tia.kill_switch_states', 'INSERT')")
# La limite d'abord, lue par la condition : elle vaut avant l'écriture, et pour cette seule instruction.
_COPY: Final = text(
    "WITH limits AS MATERIALIZED (SELECT set_config('lock_timeout', :lock_ms, true) AS lock_timeout) "
    "INSERT INTO tia.kill_switch_commands (command_id, level, origin, issued_at, payload, payload_sha256) "
    "SELECT CAST(:id AS uuid), CAST(:level AS text), CAST(:origin AS text), CAST(:issued_at AS timestamptz), "
    "CAST(:payload AS text), CAST(:sha AS text) "
    "FROM limits WHERE limits.lock_timeout IS NOT NULL ON CONFLICT (command_id) DO NOTHING"
)

_WRONG_ROLE: Final = "copie de l'arrêt d'urgence : ce rôle de la base ne peut pas écrire l'état"
_OTHER_CONTENT: Final = "copie de l'arrêt d'urgence : un arrêt déjà en base porte un autre contenu"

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
        idle_timeout: timedelta = DEFAULT_IDLE_TIMEOUT,
    ) -> None:
        if not accounts:
            raise ValueError("la copie de l'arrêt d'urgence porte sur au moins un compte")
        self._engine = engine
        self._store = ContractStore(engine)
        self._stops = stops
        self._accounts = accounts
        self._lock_ms = str(_milliseconds(lock_timeout))
        limits = (
            ("idle_in_transaction_session_timeout", idle_timeout),
            ("lock_timeout", lock_timeout),
            ("statement_timeout", statement_timeout),
        )
        self._limits = tuple(text(f"SET LOCAL {name} = {_milliseconds(delay)}") for name, delay in limits)

    def copy(self) -> tuple[str, ...]:
        """Met la base en accord avec l'arrêt local ; rend ce qui a échoué (vide = copie à jour). Ne lève pas."""
        failures: list[str] = []
        try:
            commands = self._active()
        except JOURNAL_ERRORS as error:
            commands = ()
            failures.append(f"journal de l'arrêt d'urgence indisponible ({type(error).__name__})")
        try:
            failure = self._copy_commands(commands) if commands else None
            if failure is not None:
                return (*failures, failure)
            if not self._copy_state():
                failures.append("arrêt d'urgence illisible : aucun niveau copié sur ce doute")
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
                    if _copied(connection, stop):
                        return stop
        except (*JOURNAL_ERRORS, SQLAlchemyError) as error:
            _log.error("kill_switch_copy_not_confirmed", error_type=type(error).__name__)
        return None

    def _copy_commands(self, commands: Iterable[KillSwitchCommand]) -> str | None:
        """Avant tout verrou ; rend ce qui empêche d'écrire l'état. Un rôle qui ne peut pas écrire l'état n'écrit rien.
        Un autre contenu, trouvé avant ou juste après l'écriture, n'arrête pas la copie des autres arrêts."""
        ordered = sorted(commands, key=lambda command: (-LEVEL_RANK[command.level], command.issued_at))
        with self._engine.begin() as connection:
            self._limit(connection)
            if not connection.execute(_MAY_WRITE).scalar_one():
                _log.error("kill_switch_copy_role_refused")
                return _WRONG_ROLE
            found = {command.command_id: _copied(connection, command) for command in ordered}
        missing = [command for command in ordered if found[command.command_id] is None]
        if missing:
            with self._engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
                for command in missing:
                    self._write(connection, command)
                    found[command.command_id] = _copied(connection, command)  # un autre service a pu écrire la sienne
        if all(found.values()):
            return None
        _log.critical("kill_switch_copy_conflict")
        return _OTHER_CONTENT

    def _write(self, connection: Connection, command: KillSwitchCommand) -> None:
        payload, sha = payload_of(command)
        connection.execute(
            _COPY,
            {
                "lock_ms": self._lock_ms,
                "id": command.command_id,
                "level": command.level.value,
                "origin": command.origin.value,
                "issued_at": command.issued_at,
                "payload": payload,
                "sha": sha,
            },
        )

    def _copy_state(self) -> bool:
        """Sous le verrou de la copie. ``False`` : un compte au moins est illisible."""
        with self._engine.begin() as connection:
            self._limit(connection)
            connection.execute(_LOCK, {"k": COPY_LOCK_KEY})
            states = tuple(self._stops.state(account) for account in self._accounts)
            wanted = state_to_write(states, _last(connection))
            if wanted is not None:
                self._store.put(wanted, connection=connection)
        return None not in states

    def _active(self) -> tuple[KillSwitchCommand, ...]:
        found = {stop.command_id: stop for account in self._accounts for stop in self._stops.active_stops(account)}
        return tuple(found.values())

    def _limit(self, connection: Connection) -> None:
        for limit in self._limits:
            connection.execute(limit)


def _copied(connection: Connection, command: KillSwitchCommand) -> bool | None:
    """``None`` : pas encore en base. ``False`` : en base, avec un autre contenu."""
    row = connection.execute(_COPIED, {"id": command.command_id}).one_or_none()
    return None if row is None else (row.payload, row.payload_sha256) == payload_of(command)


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
