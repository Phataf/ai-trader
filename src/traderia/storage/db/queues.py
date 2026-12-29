"""Files de messages sur PostgreSQL (jalon 1.2) : livraison **au moins une fois**, dédoublonnage à la publication.

Garanties et limites, à ne pas confondre :

- Publication idempotente : ``(file, clé de dédoublonnage)`` est unique. Republier le même corps est sans effet ;
  republier un autre corps sous la même clé est une erreur (``QueueConflictError``).
- Publication transactionnelle : ``publish(..., connection=...)`` écrit le message dans la transaction de l'écriture
  métier (boîte d'envoi) ; si la transaction est annulée, le message n'existe pas.
- Réclamation exclusive : ``FOR UPDATE SKIP LOCKED``, aussi pour un seul message nommé par son numéro
  (``claim_this``). Une ligne tenue par un autre programme ne se fait jamais attendre. Un message réclamé porte un bail
  (``lease_until``). Un consommateur arrêté brutalement ne bloque rien : à l'expiration du bail, un autre consommateur
  le reprend.
- Jeton d'exclusion : chaque réclamation incrémente ``attempts`` ; un acquittement ou un échec n'est accepté que du
  détenteur du bail courant (``LeaseLostError`` sinon). Un consommateur dont le bail a expiré ne peut plus rien
  acquitter.
- Échec passager : nouvel essai après un délai croissant ; au-delà de ``max_attempts``, le message passe en lettres
  mortes (``dead``) et n'est plus distribué ; il reste consultable.

**Un message peut donc être traité plus d'une fois** (arrêt entre le traitement et l'acquittement). Chaque consommateur
est idempotent. En particulier, la file ``exec.commands`` ne garantit **pas** qu'un ordre est exécuté au plus une fois
chez XM : cette garantie vient de la passerelle (``command_id``, commentaire d'ordre, état ``UNKNOWN`` puis
réconciliation, jamais de renvoi), pas de la file.

Les horaires (disponibilité, bail) viennent de l'horloge injectée ; les droits (qui produit, qui consomme) sont imposés
par la base (sécurité au niveau des lignes, table ``tia.queue_acl``).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Final

from sqlalchemy import Connection, Engine, Row, text

from traderia.core.ports import Clock
from traderia.storage.db.roles import QUEUES

NOTIFY_CHANNEL: Final = "traderia_queue"
_ERROR_MAX: Final = 500


class QueueError(RuntimeError):
    pass


class QueueConflictError(QueueError):
    """Même clé de dédoublonnage, corps différent : jamais écrasé."""


class LeaseLostError(QueueError):
    """Le bail a expiré et le message a été repris (ou traité) ailleurs : l'opération est refusée."""


@dataclass(frozen=True, slots=True)
class Message:
    message_id: int
    queue: str
    dedup_key: str
    body: Mapping[str, Any]
    attempts: int
    max_attempts: int
    claimed_by: str
    lease_until: datetime


@dataclass(frozen=True, slots=True)
class Waiting:
    """Un message vu dans la file, sans être réclamé : aucun bail, et il a pu partir depuis."""

    message_id: int
    dedup_key: str
    body: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class Published:
    message_id: int
    duplicate: bool


def _dump(body: Mapping[str, Any]) -> str:
    return json.dumps(dict(body), ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def backoff(attempts: int, *, base_seconds: float = 2.0, cap_seconds: float = 300.0) -> timedelta:
    """Délai avant le nouvel essai : 2, 4, 8… secondes, plafonné. Déterministe (pas d'aléa dans les tests)."""
    return timedelta(seconds=min(cap_seconds, base_seconds * 2 ** max(0, attempts - 1)))


class PgQueue:
    def __init__(self, engine: Engine, queue: str, clock: Clock, *, lease: timedelta = timedelta(seconds=30)) -> None:
        if queue not in QUEUES:
            raise ValueError(f"file inconnue : {queue}")
        if lease <= timedelta(0):
            raise ValueError("bail nul ou négatif")
        self._engine, self.queue, self._clock, self._lease = engine, queue, clock, lease

    # --- production ----------------------------------------------------------------------------------------------

    def publish(
        self,
        dedup_key: str,
        body: Mapping[str, Any],
        *,
        available_at: datetime | None = None,
        max_attempts: int = 5,
        connection: Connection | None = None,
    ) -> Published:
        if connection is None:
            with self._engine.begin() as own:
                return self._publish(own, dedup_key, body, available_at, max_attempts)
        return self._publish(connection, dedup_key, body, available_at, max_attempts)

    def _publish(
        self,
        connection: Connection,
        dedup_key: str,
        body: Mapping[str, Any],
        available_at: datetime | None,
        max_attempts: int,
    ) -> Published:
        payload = _dump(body)
        row = connection.execute(
            text(
                "INSERT INTO tia.queue_messages (queue, dedup_key, body_json, available_at, max_attempts) "
                "VALUES (:q, :k, :b, :at, :max) ON CONFLICT (queue, dedup_key) DO NOTHING RETURNING message_id"
            ),
            {
                "q": self.queue,
                "k": dedup_key,
                "b": payload,
                "at": available_at or self._clock.now(),
                "max": max_attempts,
            },
        ).first()
        if row is not None:
            connection.execute(text("SELECT pg_notify(:c, :q)"), {"c": NOTIFY_CHANNEL, "q": self.queue})
            return Published(int(row.message_id), duplicate=False)
        existing = connection.execute(
            text("SELECT message_id, body_json FROM tia.queue_messages WHERE queue = :q AND dedup_key = :k"),
            {"q": self.queue, "k": dedup_key},
        ).one()
        if existing.body_json != payload:
            raise QueueConflictError(f"{self.queue} : clé {dedup_key!r} déjà publiée avec un autre contenu")
        return Published(int(existing.message_id), duplicate=True)

    # --- consommation --------------------------------------------------------------------------------------------

    def claim(self, worker: str, *, limit: int = 1) -> list[Message]:
        """Réclame jusqu'à ``limit`` messages prêts ou dont le bail a expiré. Un bail expiré au-delà du nombre
        d'essais envoie le message en lettres mortes au lieu de le redistribuer."""
        now = self._clock.now()
        with self._engine.begin() as connection:
            self._bury(connection, now)
            rows = connection.execute(
                text(
                    "UPDATE tia.queue_messages m SET status = 'claimed', claimed_by = :w, lease_until = :until, "
                    "attempts = m.attempts + 1 "
                    "WHERE m.message_id IN ("
                    "  SELECT message_id FROM tia.queue_messages WHERE queue = :q AND ("
                    "    (status = 'ready' AND available_at <= :now) OR (status = 'claimed' AND lease_until < :now))"
                    "  ORDER BY available_at, message_id LIMIT :n FOR UPDATE SKIP LOCKED) "
                    "RETURNING message_id, dedup_key, body_json, attempts, max_attempts, lease_until"
                ),
                {"q": self.queue, "w": worker, "now": now, "until": now + self._lease, "n": limit},
            ).all()
        return sorted((self._message(row, worker) for row in rows), key=lambda message: message.message_id)

    def first(self) -> Waiting | None:
        """Le message que ``claim`` réclamerait maintenant, laissé dans la file. ``None`` : aucun."""
        now = self._clock.now()
        with self._engine.begin() as connection:
            self._bury(connection, now)
            row = connection.execute(
                text(
                    "SELECT message_id, dedup_key, body_json FROM tia.queue_messages WHERE queue = :q AND ("
                    "  (status = 'ready' AND available_at <= :now) OR (status = 'claimed' AND lease_until < :now)) "
                    "ORDER BY available_at, message_id LIMIT 1"
                ),
                {"q": self.queue, "now": now},
            ).first()
        if row is None:
            return None
        return Waiting(message_id=int(row.message_id), dedup_key=str(row.dedup_key), body=json.loads(row.body_json))

    def claim_this(self, worker: str, message_id: int) -> Message | None:
        """Réclame ce message et aucun autre, sous les conditions de ``claim``. ``None`` : il n'est plus à prendre, ou
        un autre programme tient sa ligne ; rien ne l'attend."""
        now = self._clock.now()
        with self._engine.begin() as connection:
            row = connection.execute(
                text(
                    "UPDATE tia.queue_messages m SET status = 'claimed', claimed_by = :w, lease_until = :until, "
                    "attempts = m.attempts + 1 "
                    "WHERE m.message_id IN ("
                    "  SELECT message_id FROM tia.queue_messages WHERE queue = :q AND message_id = :id AND ("
                    "    (status = 'ready' AND available_at <= :now) OR "
                    "    (status = 'claimed' AND lease_until < :now AND attempts < max_attempts)) "
                    "  FOR UPDATE SKIP LOCKED) "
                    "RETURNING message_id, dedup_key, body_json, attempts, max_attempts, lease_until"
                ),
                {"q": self.queue, "id": message_id, "w": worker, "now": now, "until": now + self._lease},
            ).first()
        return None if row is None else self._message(row, worker)

    def _bury(self, connection: Connection, now: datetime) -> None:
        """Un bail expiré au dernier essai : le message part en lettres mortes."""
        connection.execute(
            text(
                "UPDATE tia.queue_messages SET status = 'dead', lease_until = NULL, done_at = :now, "
                "last_error = 'bail expiré au dernier essai' "
                "WHERE queue = :q AND status = 'claimed' AND lease_until < :now AND attempts >= max_attempts"
            ),
            {"q": self.queue, "now": now},
        )

    def _message(self, row: Row[Any], worker: str) -> Message:
        return Message(
            message_id=int(row.message_id),
            queue=self.queue,
            dedup_key=str(row.dedup_key),
            body=json.loads(row.body_json),
            attempts=int(row.attempts),
            max_attempts=int(row.max_attempts),
            claimed_by=worker,
            lease_until=row.lease_until,
        )

    def _fenced(self, message: Message, assignments: str, params: Mapping[str, Any]) -> None:
        with self._engine.begin() as connection:
            result = connection.execute(
                text(
                    f"UPDATE tia.queue_messages SET {assignments} "  # noqa: S608 - affectations constantes du module
                    "WHERE message_id = :id AND status = 'claimed' AND claimed_by = :w AND attempts = :a "
                    "AND lease_until >= :now"
                ),
                {"id": message.message_id, "w": message.claimed_by, "a": message.attempts, **params},
            )
            if result.rowcount != 1:
                raise LeaseLostError(f"{self.queue} : message {message.message_id}, bail perdu")

    def ack(self, message: Message) -> None:
        now = self._clock.now()
        self._fenced(message, "status = 'done', lease_until = NULL, done_at = :now", {"now": now})

    def extend(self, message: Message) -> Message:
        """Prolonge le bail d'un traitement long (battement de cœur)."""
        now = self._clock.now()
        until = now + self._lease
        self._fenced(message, "lease_until = :until", {"now": now, "until": until})
        return replace(message, lease_until=until)

    def fail(self, message: Message, error: str, *, retry_after: timedelta | None = None) -> bool:
        """Échec du traitement. Rend ``True`` si un nouvel essai est prévu, ``False`` si le message part en lettres
        mortes. ``error`` est un court motif sans secret ni contenu externe (tronqué)."""
        now = self._clock.now()
        detail = error[:_ERROR_MAX]
        if message.attempts >= message.max_attempts:
            self._fenced(
                message,
                "status = 'dead', lease_until = NULL, done_at = :now, last_error = :e",
                {"now": now, "e": detail},
            )
            return False
        self._fenced(
            message,
            "status = 'ready', lease_until = NULL, claimed_by = NULL, available_at = :at, last_error = :e",
            {"now": now, "e": detail, "at": now + (retry_after or backoff(message.attempts))},
        )
        return True

    # --- supervision ---------------------------------------------------------------------------------------------

    def counts(self) -> dict[str, int]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                text("SELECT status, count(*) AS n FROM tia.queue_messages WHERE queue = :q GROUP BY status"),
                {"q": self.queue},
            ).all()
        return {str(row.status): int(row.n) for row in rows}


class QueueListener:
    """Écoute les publications (``LISTEN``), ouverte **avant** de vérifier la file pour ne manquer aucun réveil. Un
    réveil n'est qu'un indice : le consommateur réclame ensuite normalement et interroge aussi à intervalle régulier.

    ``with QueueListener(engine) as listener: ... listener.wait(5.0)``
    """

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._raw: Any = None

    def __enter__(self) -> QueueListener:
        self._raw = self._engine.raw_connection()
        driver = self._raw.driver_connection
        if driver is None:
            raise QueueError("connexion PostgreSQL indisponible")
        driver.autocommit = True
        driver.execute(f"LISTEN {NOTIFY_CHANNEL}")
        return self

    def wait(self, timeout_seconds: float) -> list[str]:
        """Rend les files notifiées depuis l'ouverture ou le dernier appel (au plus une attente de ``timeout``)."""
        driver = self._raw.driver_connection
        return [notice.payload for notice in driver.notifies(timeout=timeout_seconds, stop_after=1)]

    def __exit__(self, *_: object) -> None:
        if self._raw is not None:
            self._raw.invalidate()  # connexion en mode autocommit et à l'écoute : jamais rendue au pool
            self._raw = None
