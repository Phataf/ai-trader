"""Audit local chaîné (jalon 1.1, étape 7 ; ADR 0018 et 0023). PostgreSQL prendra le relais au jalon 1.2 avec la
même règle de chaînage ; ce fichier reste la trace locale des services de contrôle et de la CLI.

Deux chaînes se recoupent : celle des événements (``AuditEvent.prev_hash`` et ``hash = chain_hash(événement)``,
contrat figé v1) et celle du transport (``ChainedLog`` : verrou entre processus, ancre de tête, écriture
interrompue). La vérification exige les deux. La charge passe par le filtre de rédaction avant tout calcul
d'empreinte : un secret enregistré auprès du ``SecretScrubber``, une clé sensible ou une ``SecretValue`` n'atteint
jamais le fichier (AC1-03).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from pydantic import ValidationError

from traderia.core.contracts import AuditEvent
from traderia.core.contracts.events import AuditCategory
from traderia.core.ids import uuid7
from traderia.core.ports import Clock
from traderia.core.signing import chain_hash
from traderia.observability.logging import SecretScrubber, redact_value
from traderia.storage.chained_log import ChainedLog, ChainedStream, ChainIntegrityError, Checkpoint, Record

GENESIS: Final = "0" * 64


@dataclass(frozen=True, slots=True)
class AuditVerification:
    events: int
    head_hash: str
    head: Checkpoint | None = None


def _events(records: Sequence[Record]) -> list[AuditEvent]:
    events: list[AuditEvent] = []
    prev = GENESIS
    for record in records:
        try:
            event = AuditEvent.model_validate(record.body)
        except ValidationError as exc:
            raise ChainIntegrityError(f"audit, enregistrement {record.seq} : événement non conforme") from exc
        if event.seq != len(events) or event.prev_hash != prev or event.hash != chain_hash(event):
            raise ChainIntegrityError(f"audit, enregistrement {record.seq} : chaîne des événements rompue")
        events.append(event)
        prev = event.hash
    return events


def verify_audit(path: Path | ChainedStream, checkpoint: Checkpoint | None = None) -> AuditVerification:
    """Vérifie les deux chaînes, l'ancre et, si fourni, le point de contrôle externe. ``head`` est le point de
    contrôle à recopier hors du poste pour la vérification suivante."""
    log: ChainedStream = ChainedLog(path) if isinstance(path, Path) else path
    records = log.read(checkpoint)
    events = _events(records)
    head = Checkpoint(records[-1].seq, records[-1].hash) if records else None
    return AuditVerification(events=len(events), head_hash=events[-1].hash or GENESIS if events else GENESIS, head=head)


class AuditLog:
    def __init__(
        self, path: Path | ChainedStream, clock: Clock, *, actor: str, scrubber: SecretScrubber | None = None
    ) -> None:
        self._log: ChainedStream = ChainedLog(path) if isinstance(path, Path) else path
        self._clock = clock
        self._actor = actor
        self._scrubber = scrubber

    def events(self) -> list[AuditEvent]:
        return _events(self._log.read())

    def record(
        self,
        category: AuditCategory,
        action: str,
        *,
        subject_id: str | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> AuditEvent:
        clean = {key: redact_value(key, value, self._scrubber) for key, value in (payload or {}).items()}
        occurred_at = self._clock.now()
        built: list[AuditEvent] = []

        def build(records: Sequence[Record]) -> Mapping[str, Any]:
            # longueur et dernier événement seulement : sur PostgreSQL, seul l'enregistrement de tête est relu
            last = AuditEvent.model_validate(records[-1].body) if records else None
            draft = AuditEvent(
                event_id=uuid7(),
                seq=len(records),
                occurred_at=occurred_at,
                actor=self._actor,
                category=category,
                action=action,
                subject_id=subject_id,
                payload=clean,
                prev_hash=last.hash if last is not None and last.hash else GENESIS,
            )
            event = draft.model_copy(update={"hash": chain_hash(draft)})
            built.append(event)
            return event.model_dump(mode="json")

        self._log.append(build)
        return built[-1]  # un ajout sans verrou a pu recommencer : seul le dernier est écrit
