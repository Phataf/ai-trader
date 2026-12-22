"""Registres anti-rejeu des documents versionnés du propriétaire : mandats et budgets globaux de perte
(jalon 1.1, étape 5 ; ADR 0023 et 0030). Aucune IA : règles déterministes, état persistant, échec fermé.

Règles d'enregistrement, après vérification par ``traderia.config`` (signature, forme canonique, mode, échéance) :

- une enveloppe déjà vue est un rejeu ;
- un premier document commence à la version 1 ; ensuite chaque version succède exactement à la dernière enregistrée
  (une version ancienne, déjà vue ou qui saute une version est refusée), même après un redémarrage ;
- un document expiré à l'instant de réception est refusé (``verify_document``) ;
- l'horloge du service ne recule pas sous le dernier instant de réception enregistré (``ClockRegressionError``) ;
- un mandat ne change jamais de mode d'une version à l'autre : démo et réel sont des mandats distincts ;
- prise d'effet (``activation``, ADR 0032) : un mandat de **démo** prend effet dès sa réception (au plus tôt à
  ``valid_from``), sans délai artificiel ; en **réel** (mandats réels, budget global), un pur resserrement de la
  version en vigueur **et** de la dernière version enregistrée prend effet immédiatement, toute autre version, y
  compris la première, après le délai (``mandate_increase_delay_hours``, 24 heures au moins) compté depuis la
  **réception par le service**, jamais depuis ``signed_at`` ou ``issued_at``.

Document en vigueur à l'instant t : la plus haute version dont la prise d'effet est passée, si elle est valide à t.
Sinon aucun document : on ne retombe jamais sur une version antérieure.

Dernier document signé à l'instant t (``last_signed``) : la même version la plus haute dont la prise d'effet est
passée, **même expirée**, marquée comme telle. Il sert à compter les positions existantes sur le dernier mandat signé
(décision du propriétaire), jamais à ouvrir une entrée : le chemin d'une entrée ne lit que ``active``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from traderia.config import verify_document
from traderia.core.contracts import (
    DEFAULT_EVALUATION_WINDOWS,
    GlobalLossBudget,
    Mandate,
    SignedEnvelope,
    TradingMode,
    global_loss_budget_change_is_tightening,
    mandate_change_is_tightening,
)
from traderia.core.ports import ClockRegressionError
from traderia.core.provenance import EnvironmentKind
from traderia.core.signing import Verified, canonical_json, sha256_hex
from traderia.storage.chained_log import ChainedLog, ChainedStream, Record

CLOCK_TOLERANCE = timedelta(seconds=2)


class RegistryRefusedError(Exception):
    """Document refusé par le registre (rejeu, version, expiration)."""


@dataclass(frozen=True, slots=True)
class RegistryEntry[D]:
    seq: int
    doc_id: str
    version: int
    document: D
    envelope_sha256: str
    content_sha256: str
    key_id: str
    signed_at: datetime
    received_at: datetime
    effective_at: datetime
    immediate: bool


@dataclass(frozen=True, slots=True)
class LastSigned[D]:
    """Dernière version signée ayant pris effet, même expirée : elle sert à compter les positions existantes, jamais
    à ouvrir une entrée."""

    document: D
    expired: bool


def activation[D: Mandate | GlobalLossBudget](
    *,
    previous: Sequence[D],
    in_force: D | None,
    new: D,
    now: datetime,
    delay: timedelta,
    is_tightening: Callable[[D, D], bool],
) -> tuple[datetime, bool]:
    """Instant de prise d'effet et caractère immédiat d'une nouvelle version (règle pure, ADR 0023 et 0032).

    ``previous`` : versions déjà enregistrées du même document, dans l'ordre. Lève ``RegistryRefusedError`` si le
    mode change entre deux versions d'un mandat : un changement de mode ne contourne jamais les protections du réel.
    """
    if isinstance(new, Mandate):
        if any(isinstance(p, Mandate) and p.mode is not new.mode for p in previous):
            raise RegistryRefusedError("un mandat ne change pas de mode : créez un mandat distinct")
        if new.mode is TradingMode.DEMO:
            return max(now, new.valid_from), True
    last = previous[-1] if previous else None
    immediate = last is not None and is_tightening(last, new) and (in_force is None or is_tightening(in_force, new))
    return max(now if immediate else now + delay, new.valid_from), immediate


def _valid_until(document: object) -> datetime | None:
    value = getattr(document, "valid_until", None)
    return value if isinstance(value, datetime) else None


class DocumentRegistry[D: Mandate | GlobalLossBudget]:
    def __init__(
        self,
        path: Path | ChainedStream,
        model_type: type[D],
        *,
        id_of: Callable[[D], str],
        is_tightening: Callable[[D, D], bool],
        increase_delay: timedelta,
        environment: EnvironmentKind = EnvironmentKind.OPERATIONAL,
    ) -> None:
        """``environment`` : type lu dans la base qui porte ce registre (comptes qu'un mandat peut viser)."""
        if increase_delay < timedelta(hours=DEFAULT_EVALUATION_WINDOWS.mandate_increase_delay_hours):
            raise ValueError("le délai d'une hausse ne descend pas sous son plancher (24 heures)")
        self._log: ChainedStream = ChainedLog(path) if isinstance(path, Path) else path
        self._type: type[D] = model_type
        self._id_of: Callable[[D], str] = id_of
        self._is_tightening: Callable[[D, D], bool] = is_tightening
        self._delay = increase_delay
        self._environment = environment

    # --- lecture ----------------------------------------------------------------------------------------------------

    def _entry(self, record: Record) -> RegistryEntry[D]:
        body = record.body
        envelope = SignedEnvelope.model_validate(body["envelope"])
        document = cast("D", self._type.model_validate(envelope.payload))
        return RegistryEntry(
            seq=record.seq,
            doc_id=str(body["doc_id"]),
            version=int(body["version"]),
            document=document,
            envelope_sha256=str(body["envelope_sha256"]),
            content_sha256=str(body["content_sha256"]),
            key_id=envelope.key_id,
            signed_at=envelope.signed_at,
            received_at=datetime.fromisoformat(str(body["received_at"])),
            effective_at=datetime.fromisoformat(str(body["effective_at"])),
            immediate=bool(body["immediate"]),
        )

    def entries(self) -> list[RegistryEntry[D]]:
        return [self._entry(r) for r in self._log.read()]

    def latest(self, doc_id: str) -> RegistryEntry[D] | None:
        found = [e for e in self.entries() if e.doc_id == doc_id]
        return found[-1] if found else None

    @staticmethod
    def _in_force_entry(entries: list[RegistryEntry[D]], doc_id: str, now: datetime) -> RegistryEntry[D] | None:
        effective = [e for e in entries if e.doc_id == doc_id and e.effective_at <= now]
        if not effective:
            return None
        entry = max(effective, key=lambda e: e.version)
        end = _valid_until(entry.document)
        if now < entry.document.valid_from or (end is not None and now >= end):
            return None
        return entry

    @classmethod
    def _in_force(cls, entries: list[RegistryEntry[D]], doc_id: str, now: datetime) -> D | None:
        entry = cls._in_force_entry(entries, doc_id, now)
        return entry.document if entry is not None else None

    def active(self, doc_id: str, now: datetime) -> D | None:
        return self._in_force(self.entries(), doc_id, now)

    def active_entry(self, doc_id: str, now: datetime) -> RegistryEntry[D] | None:
        """L'entrée du document que rend ``active``, avec l'empreinte de son enveloppe, lus dans une seule lecture du
        registre. Même règle, même échec fermé : un registre altéré lève ``ChainIntegrityError``."""
        return self._in_force_entry(self.entries(), doc_id, now)

    def last_signed(self, doc_id: str, now: datetime) -> LastSigned[D] | None:
        """Plus haute version ayant pris effet à ``now``, même expirée (décision du propriétaire : les positions
        existantes sont comptées sur le dernier mandat signé, sans nouvelle entrée). Même lecture que ``active`` : un
        registre altéré lève ``ChainIntegrityError``. Aucun repli sur une version antérieure ; ``None`` avant la prise
        d'effet ou avant ``valid_from``. Jamais sur le chemin d'une entrée, qui ne lit que ``active``."""
        return self._last_signed(self.entries(), doc_id, now)

    def last_signed_entries(self, now: datetime) -> list[LastSigned[D]]:
        """Ce que rend ``last_signed`` pour chaque identifiant, dans une seule lecture du registre et dans l'ordre des
        identifiants. Même règle, même échec fermé. Pour le registre d'un compte, jamais pour le chemin d'une entrée."""
        entries = self.entries()
        found = (self._last_signed(entries, doc_id, now) for doc_id in sorted({e.doc_id for e in entries}))
        return [last for last in found if last is not None]

    @staticmethod
    def _last_signed(entries: list[RegistryEntry[D]], doc_id: str, now: datetime) -> LastSigned[D] | None:
        effective = [e for e in entries if e.doc_id == doc_id and e.effective_at <= now]
        if not effective:
            return None
        document = max(effective, key=lambda e: e.version).document
        if now < document.valid_from:
            return None
        end = _valid_until(document)
        return LastSigned(document=document, expired=end is not None and now >= end)

    def in_force(self, now: datetime) -> list[D]:
        """Documents en vigueur à ``now``, un par identifiant, dans l'ordre des identifiants."""
        return [entry.document for entry in self.in_force_entries(now)]

    def in_force_entries(self, now: datetime) -> list[RegistryEntry[D]]:
        """Entrées des documents que rend ``in_force``, dans le même ordre, avec l'empreinte de chaque enveloppe."""
        entries = self.entries()
        found = (self._in_force_entry(entries, doc_id, now) for doc_id in sorted({e.doc_id for e in entries}))
        return [entry for entry in found if entry is not None]

    # --- enregistrement ---------------------------------------------------------------------------------------------

    def register(
        self, envelope: SignedEnvelope, public_keys: Mapping[str, Ed25519PublicKey], *, now: datetime
    ) -> RegistryEntry[D]:
        """Vérifie l'enveloppe (signature, forme canonique, mode, échéance) puis l'enregistre selon les règles."""
        verified: Verified[D] = verify_document(
            envelope, self._type, public_keys, now=now, environment=self._environment
        )
        document = verified.document
        doc_id = self._id_of(document)

        def build(records: Sequence[Record]) -> Mapping[str, Any]:
            entries = [self._entry(r) for r in records]
            if entries and now < entries[-1].received_at - CLOCK_TOLERANCE:
                raise ClockRegressionError("horloge du service antérieure au dernier enregistrement : refus")
            if any(e.envelope_sha256 == verified.envelope_sha256 for e in entries):
                raise RegistryRefusedError("enveloppe déjà enregistrée (rejeu)")
            mine = [e for e in entries if e.doc_id == doc_id]
            last = mine[-1] if mine else None
            if last is None and document.version != 1:
                raise RegistryRefusedError("un premier document commence à la version 1")
            if last is not None and document.version <= last.version:
                raise RegistryRefusedError(
                    f"version {document.version} déjà enregistrée ou dépassée (dernière : {last.version})"
                )
            if last is not None and document.version != last.version + 1:
                raise RegistryRefusedError(f"la version {document.version} ne succède pas à la version {last.version}")
            effective_at, immediate = activation(
                previous=[e.document for e in mine],
                in_force=self._in_force(entries, doc_id, now),
                new=document,
                now=now,
                delay=self._delay,
                is_tightening=self._is_tightening,
            )
            return {
                "kind": "document_registered",
                "doc_type": self._type.__name__,
                "doc_id": doc_id,
                "version": document.version,
                "envelope_sha256": verified.envelope_sha256,
                "content_sha256": sha256_hex(canonical_json(document)),
                "received_at": now.isoformat(),
                "effective_at": effective_at.isoformat(),
                "immediate": immediate,
                "envelope": envelope.model_dump(mode="json"),
            }

        return self._entry(self._log.append(build))


def mandate_registry(
    path: Path | ChainedStream,
    increase_delay_hours: int = 24,
    *,
    environment: EnvironmentKind = EnvironmentKind.OPERATIONAL,
) -> DocumentRegistry[Mandate]:
    return DocumentRegistry(
        path,
        Mandate,
        id_of=lambda m: m.mandate_id,
        is_tightening=mandate_change_is_tightening,
        increase_delay=timedelta(hours=increase_delay_hours),
        environment=environment,
    )


def global_budget_registry(
    path: Path | ChainedStream, increase_delay_hours: int = 24
) -> DocumentRegistry[GlobalLossBudget]:
    return DocumentRegistry(
        path,
        GlobalLossBudget,
        id_of=lambda b: b.budget_id,
        is_tightening=global_loss_budget_change_is_tightening,
        increase_delay=timedelta(hours=increase_delay_hours),
    )
