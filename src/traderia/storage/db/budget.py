"""Budgets de requêtes du courtier partagés et bail du connecteur, en PostgreSQL (migration 0007).

- ``ConnectorLease`` : prise, battement et libération du bail d'un terminal ; rend le jeton de génération (fencing).
- ``PgSharedBudget`` : implémente le port ``SharedBudget`` du connecteur (``traderia.mt5.rate_limit``, par typage
  structurel) au moyen de ``tia.reserve_broker_budget``. Les plafonds sont ceux de ``tia.broker_budget_ceilings`` :
  les valeurs que passe l'appelant ne servent qu'au diagnostic, jamais à la décision (un connecteur bogué ne peut pas
  relever un plafond). Base injoignable, bail perdu, battement périmé ou clé sans plafond :
  ``SharedBudgetUnavailableError`` (absence de transmission certaine : l'appel au terminal n'a pas lieu).
- ``sync_ceilings`` (``tia_ops``, au déploiement) : écrit les plafonds de ``config/compliance.yaml`` pour un VPS, ses
  terminaux et ses comptes, avec l'empreinte du fichier (``compliance_sha256``) ; chaque changement laisse une ligne
  dans ``tia.broker_budget_ceiling_history`` (qui, quand, depuis quelle configuration).
- ``purge_reservations`` (``tia_ops``) : retire les réservations plus vieilles que la rétention (14 jours calendaires
  par défaut, jamais moins de 24 h). Le rapport « dans les débits » (AC1-29) se calcule avant toute purge.
"""

from __future__ import annotations

import hashlib
import re
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Final
from uuid import UUID

from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from traderia.core.contracts.compliance import RateLimitPolicy
from traderia.core.contracts.enums import RequestCategory
from traderia.core.ports import BrokerDisconnectedError
from traderia.observability.logging import get_logger

DEFAULT_RETENTION_DAYS: Final = 14
MIN_RETENTION_SECONDS: Final = 86_400
WINDOW_SECONDS: Final = 60
MAX_KEYS: Final = 16  # borne de ``tia.reserve_broker_budget``
_SHA256: Final = re.compile(r"[0-9a-f]{64}")

_log = get_logger(__name__)


def _reason(exc: BaseException) -> str:
    """Code de raison seulement (SQLSTATE ou type) : jamais de chaîne de connexion ni de message du serveur."""
    code = getattr(getattr(exc, "orig", None), "sqlstate", None)
    return str(code) if code else type(exc).__name__


class SharedBudgetUnavailableError(BrokerDisconnectedError):
    """Budget partagé injoignable ou refusé (bail, plafond) : l'appel n'a PAS eu lieu, et c'est certain."""


class LeaseError(RuntimeError):
    """Bail du terminal tenu par un autre processus, lié à un autre compte, ou perdu."""


_LEASE_LOST: Final = "55P03"  # lock_not_available, levé par les fonctions SQL du bail et de la réservation
_NO_LOCK_LIMIT: Final = text("SET LOCAL lock_timeout = 0")
"""Première instruction de la prise et du battement. PostgreSQL rend le même code quand l'attente d'un verrou dépasse la
limite de la connexion ; or chaque passage d'une commande verrouille la ligne du bail (migration 0018). Sans limite de
verrou, ``55P03`` ne vient que des fonctions du bail. ``statement_timeout`` borne alors l'attente, sous un autre code,
qui ne prouve aucune perte : la connexion du service simulé en pose un (10 s). Tout autre service doit poser le sien,
sinon l'attente n'a pas de borne."""


def _lease_lost(exc: BaseException) -> bool:
    """Perte prouvée du bail : la prise ou le battement refusé par la fonction SQL (bail tenu par un autre processus,
    génération dépassée). Ne se lit que sur ces deux chemins, où ``_NO_LOCK_LIMIT`` empêche une simple attente de
    prendre ce code : elle passerait pour une perte et couperait les sorties sans raison."""
    return getattr(getattr(exc, "orig", None), "sqlstate", None) == _LEASE_LOST


@dataclass(slots=True)
class ConnectorLease:
    """Bail du terminal, et preuve locale pour la fenêtre d'envoi (``traderia.mt5.lease_window``, par typage
    structurel). ``proven_at`` est l'instant monotone pris avant la dernière prise, le dernier battement ou le dernier
    renouvellement réussis.
    Tout échec l'efface ; le prochain battement réussi la rend (la fonction SQL contrôle la génération). Une perte
    prouvée (refus du battement ou de la prise pour un processus qui tenait le bail) exclut le processus, qui ne fait
    plus aucun appel à la base."""

    engine: Engine  # rôle tia_exec
    terminal_ref: str
    account_ref: str
    process_id: UUID
    generation: int | None = None
    monotonic: Callable[[], float] = time.monotonic
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _proven_at: float | None = field(default=None, repr=False)
    _excluded: bool = field(default=False, repr=False)
    _released: bool = field(default=False, repr=False)  # un appel fini après la libération ne rend aucune preuve

    def proven_at(self) -> float | None:
        with self._lock:
            return self._proven_at

    def excluded(self) -> bool:
        with self._lock:
            return self._excluded

    def record_failure(self, exc: BaseException, *, proves_loss: bool = False) -> None:
        """Tout échec efface la preuve. Perte prouvée (``proves_loss`` : refus ``lock_not_available`` du battement ou
        de la prise, pour un processus qui tenait le bail) : une autre génération tient le bail, le processus est
        exclu et ne fait plus aucun appel. Un bail périmé seul ne fait jamais refuser un battement ; un refus de
        réservation (battement périmé) n'efface donc que la preuve, comme une issue inconnue : le prochain battement
        réussi la rend, la fonction SQL prouvant notre génération."""
        with self._lock:
            self._proven_at = None
            if proves_loss and _lease_lost(exc) and self.generation is not None:
                self._excluded = True

    def renewed(self, proven_at: float, generation: int) -> None:
        """Battement réussi dans l'instruction qui écrit le départ d'une sortie (``command_journal``). ``proven_at`` est
        pris avant l'appel. La preuve ne recule jamais ; un processus exclu, un bail libéré ou une autre génération n'en
        tirent rien."""
        with self._lock:
            if self._excluded or self._released or self.generation != generation:
                return
            self._proven_at = proven_at if self._proven_at is None else max(self._proven_at, proven_at)

    def refuse_if_excluded(self, call: str) -> None:
        """Processus exclu : aucun appel à la base, jamais (il ne peut ni rafraîchir ni disputer le bail d'un
        successeur) ; seul un redémarrage, donc un nouveau processus, reprend."""
        if self.excluded():
            _log.critical(
                "connector_lease_call_refused_excluded",
                call=call,
                terminal_ref=self.terminal_ref,
                account_ref=self.account_ref,
            )
            raise LeaseError("bail perdu : processus exclu, redémarrage requis")

    def acquire(self) -> int:
        """Prend le bail (ou le reprend s'il est périmé) ; ``LeaseError`` s'il est tenu par un autre processus, ou
        sans appel à la base si ce processus est exclu."""
        self.refuse_if_excluded("acquire")
        started = self.monotonic()
        try:
            with self.engine.begin() as connection:
                connection.execute(_NO_LOCK_LIMIT)
                generation = connection.execute(
                    text("SELECT tia.acquire_connector_lease(:terminal, :account, :process)"),
                    {"terminal": self.terminal_ref, "account": self.account_ref, "process": self.process_id},
                ).scalar_one()
        except SQLAlchemyError as exc:
            self.record_failure(exc, proves_loss=True)
            raise LeaseError(f"bail du terminal {self.terminal_ref} refusé") from exc
        with self._lock:
            self.generation = int(generation)
            self._proven_at = started
            self._released = False
        return self.generation

    def token(self) -> int:
        with self._lock:
            if self.generation is None:
                raise LeaseError("bail non pris")
            return self.generation

    def heartbeat(self) -> None:
        self.refuse_if_excluded("heartbeat")
        started = self.monotonic()
        try:
            with self.engine.begin() as connection:
                connection.execute(_NO_LOCK_LIMIT)
                connection.execute(
                    text("SELECT tia.heartbeat_connector_lease(:terminal, :process, :generation)"),
                    {"terminal": self.terminal_ref, "process": self.process_id, "generation": self.token()},
                )
        except SQLAlchemyError as exc:
            self.record_failure(exc, proves_loss=True)
            raise LeaseError(f"bail du terminal {self.terminal_ref} perdu") from exc
        with self._lock:
            if not self._released:
                self._proven_at = started

    def release(self) -> None:
        """Processus exclu : rien à libérer (le bail est à un successeur), aucun appel à la base."""
        with self._lock:
            self._proven_at = None  # avant l'appel : aucun envoi pendant ni après la libération
            self._released = True
        if self.excluded():
            _log.warning("connector_lease_release_skipped_excluded", terminal_ref=self.terminal_ref)
            return
        with self.engine.begin() as connection:
            connection.execute(
                text("SELECT tia.release_connector_lease(:terminal, :process, :generation)"),
                {"terminal": self.terminal_ref, "process": self.process_id, "generation": self.token()},
            )


@dataclass(frozen=True, slots=True)
class PgSharedBudget:
    lease: ConnectorLease
    vps_ref: str
    engine: Engine | None = None
    """Connexion réservée au quota (``connector_limits.quota_engine``) : la base valide elle-même chaque réservation,
    donc un programme figé ne retient personne. ``None`` : la connexion du bail, sans cette garantie ; le service XM
    refuse alors de démarrer (``connector_limits.check_connections``)."""

    def __post_init__(self) -> None:
        if self.engine is not None and self.engine.pool is self.lease.engine.pool:
            raise ValueError("quota : sa connexion doit être distincte de celle du bail")

    def reserve(self, ceilings: Mapping[str, int], at_utc: datetime) -> float:
        """Réserve une requête sous chaque clé (plafonds de la base) et rend 0, ou l'attente en secondes."""
        engine = self.lease.engine if self.engine is None else self.engine
        try:
            self.lease.refuse_if_excluded("reserve")
            generation = self.lease.token()
            with engine.begin() as connection:
                wait = connection.execute(
                    text(
                        "SELECT tia.reserve_broker_budget(:keys, :vps, :terminal, :account, :process, :generation, "
                        ":wall)"
                    ),
                    {
                        "keys": sorted(ceilings),
                        "vps": self.vps_ref,
                        "terminal": self.lease.terminal_ref,
                        "account": self.lease.account_ref,
                        "process": self.lease.process_id,
                        "generation": generation,
                        "wall": at_utc,
                    },
                ).scalar_one()
        except (SQLAlchemyError, LeaseError) as exc:
            self.lease.record_failure(exc)
            _log.error(
                "shared_budget_unavailable",
                terminal_ref=self.lease.terminal_ref,
                account_ref=self.lease.account_ref,
                reason=_reason(exc),
            )
            raise SharedBudgetUnavailableError("budget partagé indisponible ou refusé : appel non effectué") from exc
        return float(wait)


def ceiling_rows(
    policy: RateLimitPolicy,
    *,
    vps_refs: Iterable[str],
    terminal_refs: Iterable[str],
    account_refs: Iterable[str],
) -> dict[str, tuple[int, int]]:
    """Plafonds par clé (plafond, fenêtre en secondes) tirés de la politique de débits (``config/compliance.yaml``).

    Pour chaque compte et chaque catégorie partagée avec le gardien (D4) : la part du connecteur, sorties comprises
    (``…:connector``), et la part ordinaire, réserve des sorties déduite (``…:ordinary``). Le limiteur réserve ces
    clés ; une clé sans plafond fait refuser la requête (échec fermé)."""
    rows: dict[str, tuple[int, int]] = {}
    for category in RequestCategory:
        rows[f"system:{category}"] = (policy.system[category].per_minute, WINDOW_SECONDS)
        for vps in vps_refs:
            rows[f"vps:{vps}:{category}"] = (policy.per_vps[category].per_minute, WINDOW_SECONDS)
        for terminal in terminal_refs:
            rows[f"terminal:{terminal}:{category}"] = (policy.per_terminal[category].per_minute, WINDOW_SECONDS)
        for account in account_refs:
            rows[f"account:{account}:{category}"] = (policy.per_account[category].per_minute, WINDOW_SECONDS)
            if category in policy.sender_shares:
                rows[f"account:{account}:{category}:connector"] = (
                    policy.connector_per_minute(category),
                    WINDOW_SECONDS,
                )
                rows[f"account:{account}:{category}:ordinary"] = (policy.ordinary_per_minute(category), WINDOW_SECONDS)
            if category in policy.per_symbol:
                rows[f"symbol:{account}:{category}:*"] = (policy.per_symbol[category].per_minute, WINDOW_SECONDS)
    return rows


def compliance_sha256(path: Path) -> str:
    """Empreinte SHA-256 des octets du fichier de conformité dont les plafonds sont tirés."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sync_ceilings(engine: Engine, rows: Mapping[str, tuple[int, int]], *, config_sha256: str) -> int:
    """Écrit ou met à jour les plafonds (rôle ``tia_ops``, fonction ``set_broker_budget_ceiling``), en une
    transaction ; rend le nombre de plafonds changés (chacun laisse une ligne d'historique)."""
    if not _SHA256.fullmatch(config_sha256):
        raise ValueError("empreinte de configuration invalide (SHA-256 hexadécimal attendu)")
    changed = 0
    with engine.begin() as connection:
        for key, (ceiling, window) in sorted(rows.items()):
            changed += bool(
                connection.execute(
                    text("SELECT tia.set_broker_budget_ceiling(:key, :ceiling, :window, :sha)"),
                    {"key": key, "ceiling": ceiling, "window": window, "sha": config_sha256},
                ).scalar_one()
            )
    return changed


def purge_reservations(engine: Engine, *, retention_days: int = DEFAULT_RETENTION_DAYS) -> int:
    """Retire les réservations plus vieilles que la rétention (rôle ``tia_ops``) ; rend leur nombre."""
    seconds = retention_days * 86_400
    if seconds < MIN_RETENTION_SECONDS:
        raise ValueError("rétention inférieure à 24 h refusée")
    with engine.begin() as connection:
        removed = connection.execute(
            text("SELECT tia.purge_broker_budget_reservations(:seconds)"), {"seconds": seconds}
        ).scalar_one()
    return int(removed)
