"""Ce que la base dit encore d'une fermeture signée dont le texte est abîmé (ADR 0045, amendement 1).

Le texte signé portait la position, le côté et le volume. Perdu, il ne se devine pas. L'audit est une autre table : il a
gardé la position visée, sous deux empreintes (``management_command.issued``).

- **La ligne et l'audit doivent dire la même chose** : même numéro, même compte, même sorte de fermeture. La main qui a
  changé le texte a pu changer aussi les colonnes.
- **Un seul événement d'émission**, relu contre ses deux empreintes. Absent, double ou changé : aucune réponse. Sa place
  dans la chaîne entière est vérifiée ailleurs (``xm_integrity``).
- **Aucune date de la ligne abîmée n'est rendue** : une date changée cacherait un second ordre. La seule rendue est
  celle de l'audit.
- **Le volume signé n'est écrit nulle part ailleurs.** L'appelant le sait perdu.

Lecture seule. Rien ici ne dit ce que la fermeture est devenue.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Final, NamedTuple
from uuid import UUID

from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from traderia.core.contracts import AuditEvent
from traderia.core.signing import SignatureError, chain_hash
from traderia.observability.logging import get_logger
from traderia.storage.chained_log import ChainIntegrityError, record_hash
from traderia.storage.db.command_journal import connection_lost

_log = get_logger(__name__)

STREAM: Final = "services.audit"
"""Le flux où l'émetteur des fermetures écrit (``runtime.xm_stores``)."""
_ISSUED: Final = "management_command.issued"
_CLOSES: Final = frozenset({"CLOSE", "PARTIAL_CLOSE"})
_LINE: Final = text("SELECT account_ref, action, symbol FROM tia.management_commands WHERE command_id = :c")
_EVENTS: Final = text(
    "SELECT seq, prev_hash, hash, body_json FROM tia.audit_events "
    "WHERE stream = :s AND strpos(body_json, :c) > 0 ORDER BY seq"
)


class CommandLine(NamedTuple):
    """Les colonnes de la ligne abîmée, dans l'ordre de ``_LINE``."""

    account_ref: str
    action: str
    symbol: str


class AuditLine(NamedTuple):
    """Une ligne d'audit, dans l'ordre de ``_EVENTS``."""

    seq: int
    prev_hash: str
    hash: str
    body_json: str


@dataclass(frozen=True, slots=True, kw_only=True)
class LostClose:
    account_ref: str
    symbol: str  # de la ligne abîmée, et d'elle seule : à confronter au courtier
    position_ticket: int  # de l'audit
    issued_at: datetime  # de l'audit


def lost_close(command_id: UUID, line: CommandLine, events: Iterable[AuditLine]) -> LostClose | None:
    """``events`` : les lignes d'audit qui citent ce numéro. L'une d'elles changée ou illisible : une exception."""
    read = [_event(one) for one in events]
    issued = [event for event in read if event.action == _ISSUED and event.subject_id == str(command_id)]
    if len(issued) != 1 or line.action not in _CLOSES:
        return None
    [event] = issued
    expected = {"command_id": str(command_id), "account_ref": line.account_ref, "action": line.action}
    ticket = event.payload.get("position_ticket")
    if any(event.payload.get(name) != value for name, value in expected.items()) or not isinstance(ticket, int):
        return None
    return LostClose(
        account_ref=line.account_ref, symbol=line.symbol, position_ticket=ticket, issued_at=event.occurred_at
    )


def _event(line: AuditLine) -> AuditEvent:
    body = json.loads(line.body_json)
    event = AuditEvent.model_validate(body)
    if record_hash(line.seq, line.prev_hash, body) != line.hash or chain_hash(event) != event.hash:
        raise ChainIntegrityError(f"audit, enregistrement {line.seq} : empreinte invalide (modifié)")
    return event


class PgLostCloses:
    """``engine`` : sous ``tia_control``, avec les limites de durée du service. La recherche parcourt tout l'audit :
    elle ne se fait que pour une fermeture abîmée, et l'appelant garde la réponse."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def __call__(self, command_id: UUID) -> LostClose | None:
        """``None`` : la base ne permet pas de dire quelle position elle visait. Une recherche trop longue, que la base
        coupe, vaut la même réponse : elle ne doit pas faire passer les sorties pour « non examinées ». Une base qui ne
        répond plus, elle, remonte."""
        try:
            return self._read(command_id)
        except DBAPIError as error:
            if connection_lost(error):
                raise
            unusable: Exception = error
        except (ChainIntegrityError, SignatureError, ValueError) as error:  # ``ValidationError`` est une ``ValueError``
            unusable = error
        _log.error("lost_closes.audit_unusable", command_id=str(command_id), error_type=type(unusable).__name__)
        return None

    def _read(self, command_id: UUID) -> LostClose | None:
        with self._engine.connect() as connection:
            line = connection.execute(_LINE, {"c": command_id}).one_or_none()
            if line is None:
                return None
            events = connection.execute(_EVENTS, {"s": STREAM, "c": str(command_id)}).all()
        return lost_close(command_id, CommandLine(*line), [AuditLine(*one) for one in events])


__all__ = ["STREAM", "AuditLine", "CommandLine", "LostClose", "PgLostCloses", "lost_close"]
