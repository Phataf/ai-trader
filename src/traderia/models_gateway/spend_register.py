"""Registre des autorisations de dépense, révocations, témoin hors du poste et identité de l'installation (ADR 0041
révisée, n°7, étape N7-2 ; critères du n°8 approuvé pour les révocations).

Ports et implémentations en mémoire. La table en base et sa migration viennent après l'accord de la coordination ; le
témoin réel est un support distinct du poste, publié par le propriétaire.

- **Registre** : en ajout seul. Une autorisation, signée par une clé ``aispend-*``, exige une séquence strictement
  croissante pour sa clé et son installation, 7 jours au plus si c'est la première, une échéance à 30 jours au plus de
  sa réception, une clé et un document non révoqués et une horloge qui n'a pas reculé. Une révocation, signée par une
  clé ``owner-*``, vise un document ou une clé entière ; rien ne l'annule, et une clé révoquée ne revit jamais.
- **Témoin** : garde une copie des mêmes enregistrements, sans secret, et refuse de reculer. Base et témoin doivent être
  égaux ; témoin absent, illisible, d'une autre installation ou publié il y a plus de 26 h : refus. Une révocation
  connue d'un seul des deux suffit à couper.
- **Identité** : historique en ajout seul, dont la dernière ligne est l'identité courante. La base et l'hôte doivent
  donner la même installation, et la base vivante doit être celle où cette identité a été créée. Une base restaurée ou
  copiée n'autorise rien : il faut une nouvelle identité (geste du propriétaire), puis une nouvelle autorisation signée
  pour elle. Les révocations d'avant restent en vigueur.
"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal, Protocol
from uuid import UUID

from .spend_authorization import (
    MAX_VALIDITY,
    OWNER_KEY_PREFIX,
    SPEND_KEY_PREFIX,
    SpendRefusedError,
    VerifiedAuthorization,
    VerifiedRevocation,
)

FIRST_VALIDITY: Final = timedelta(days=7)
WITNESS_MAX_AGE: Final = timedelta(hours=26)

EntryKind = Literal["AUTHORIZATION", "REVOCATION"]


@dataclass(frozen=True, slots=True)
class RegisterEntry:
    """Un enregistrement, identique en base et chez le témoin. ``raw`` est le document signé, sans secret."""

    kind: EntryKind
    key_id: str
    document_id: UUID
    raw_sha256: str
    raw: bytes
    recorded_at: datetime
    deployment_id: UUID | None = None  # autorisation seulement
    sequence: int | None = None  # autorisation seulement
    revoked_document_id: UUID | None = None  # révocation seulement
    revoked_key_id: str | None = None  # révocation seulement


@dataclass(frozen=True, slots=True)
class WitnessState:
    deployment_id: UUID
    published_at: datetime
    entries: tuple[RegisterEntry, ...]


class SpendRegister(Protocol):
    def entries(self) -> tuple[RegisterEntry, ...]:
        """Tous les enregistrements, dans l'ordre. Absent, illisible ou incohérent : ``SpendRefusedError``."""
        ...


class SpendWitness(Protocol):
    def read(self) -> WitnessState:
        """État publié. Absent ou illisible : ``SpendRefusedError``."""
        ...


class InstallationIdentity(Protocol):
    def deployment_id(self) -> UUID:
        """Installation courante, si la base et l'hôte concordent ; sinon ``SpendRefusedError``."""
        ...


def sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def authorization_entry(raw: bytes, verified: VerifiedAuthorization, *, received_at: datetime) -> RegisterEntry:
    document = verified.payload
    return RegisterEntry(
        kind="AUTHORIZATION",
        key_id=verified.key_id,
        document_id=document.document_id,
        raw_sha256=sha256(raw),
        raw=raw,
        recorded_at=received_at,
        deployment_id=document.deployment_id,
        sequence=document.sequence,
    )


def revocation_entry(raw: bytes, verified: VerifiedRevocation, *, received_at: datetime) -> RegisterEntry:
    revocation = verified.payload
    return RegisterEntry(
        kind="REVOCATION",
        key_id=verified.key_id,
        document_id=revocation.document_id,
        raw_sha256=sha256(raw),
        raw=raw,
        recorded_at=received_at,
        revoked_document_id=revocation.revoked_document_id,
        revoked_key_id=revocation.revoked_key_id,
    )


def revoked(entries: Sequence[RegisterEntry], *, document_id: UUID, key_id: str) -> bool:
    return any(
        e.kind == "REVOCATION" and (e.revoked_document_id == document_id or e.revoked_key_id == key_id) for e in entries
    )


def check_authorization(
    entries: Sequence[RegisterEntry], verified: VerifiedAuthorization, *, received_at: datetime
) -> None:
    """Règles d'inscription d'une autorisation contre l'état du registre ; ``SpendRefusedError`` au premier refus. La
    base refait les mêmes contrôles dans ``ai_spend_inscribe``."""
    document, key = verified.payload, verified.key_id
    if not key.startswith(SPEND_KEY_PREFIX):
        raise SpendRefusedError("seule une clé de dépense signe une autorisation")
    _admissible(entries, received_at, document.document_id)
    if revoked(entries, document_id=document.document_id, key_id=key):
        raise SpendRefusedError("clé ou document révoqué")
    sequences = [
        e.sequence or 0
        for e in entries
        if e.kind == "AUTHORIZATION" and e.key_id == key and e.deployment_id == document.deployment_id
    ]
    if sequences and document.sequence <= max(sequences):
        raise SpendRefusedError("séquence déjà inscrite ou plus basse : rejeu refusé")
    if not sequences and document.valid_until - document.issued_at > FIRST_VALIDITY:
        raise SpendRefusedError("première autorisation de plus de 7 jours")
    if document.valid_until - received_at > MAX_VALIDITY:
        raise SpendRefusedError("échéance à plus de 30 jours de la réception")


def check_revocation(entries: Sequence[RegisterEntry], verified: VerifiedRevocation, *, received_at: datetime) -> None:
    """Règles d'inscription d'une révocation ; seule une clé du propriétaire révoque."""
    if not verified.key_id.startswith(OWNER_KEY_PREFIX):
        raise SpendRefusedError("seule une clé du propriétaire révoque")
    _admissible(entries, received_at, verified.payload.document_id)


def _admissible(entries: Sequence[RegisterEntry], received_at: datetime, document_id: UUID) -> None:
    if entries and received_at < entries[-1].recorded_at:
        raise SpendRefusedError("horloge reculée : inscription refusée")
    if any(e.document_id == document_id for e in entries):
        raise SpendRefusedError("document déjà inscrit")


class InMemorySpendRegister:
    """Registre en ajout seul. Chaque inscription lit l'état et écrit sous un même verrou : deux inscriptions
    simultanées de la même séquence n'en laissent passer qu'une."""

    def __init__(self) -> None:
        self._entries: list[RegisterEntry] = []
        self._lock = threading.Lock()

    def entries(self) -> tuple[RegisterEntry, ...]:
        with self._lock:
            return tuple(self._entries)

    def inscribe_authorization(self, raw: bytes, verified: VerifiedAuthorization, *, received_at: datetime) -> None:
        with self._lock:
            check_authorization(self._entries, verified, received_at=received_at)
            self._entries.append(authorization_entry(raw, verified, received_at=received_at))

    def inscribe_revocation(self, raw: bytes, verified: VerifiedRevocation, *, received_at: datetime) -> None:
        with self._lock:
            check_revocation(self._entries, verified, received_at=received_at)
            self._entries.append(revocation_entry(raw, verified, received_at=received_at))


class InMemoryWitness:
    """Témoin hors du poste, en mémoire pour les tests. Il refuse de reculer et ne réécrit rien."""

    def __init__(self, deployment_id: UUID) -> None:
        self._deployment = deployment_id
        self._state: WitnessState | None = None

    def read(self) -> WitnessState:
        if self._state is None:
            raise SpendRefusedError("témoin absent : IA payante refusée")
        return self._state

    def publish(self, entries: Sequence[RegisterEntry], *, at: datetime) -> None:
        current = () if self._state is None else self._state.entries
        if tuple(entries[: len(current)]) != current:
            raise SpendRefusedError("publication en recul ou différente du témoin : base restaurée ?")
        if self._state is not None and at < self._state.published_at:
            raise SpendRefusedError("horloge reculée : publication refusée")
        self._state = WitnessState(self._deployment, at, tuple(entries))


@dataclass(frozen=True, slots=True)
class IdentityRow:
    """Ligne de l'identité en base : installation et empreinte de la base au moment de sa création."""

    deployment_id: UUID
    server_id: str
    database_oid: int


class CheckedIdentity:
    """Concordance de la dernière identité en base, de l'hôte et de la base vivante."""

    def __init__(
        self, *, rows: Sequence[IdentityRow], host_deployment_id: UUID | None, live_server_id: str, live_oid: int
    ) -> None:
        self._rows = tuple(rows)
        self._host = host_deployment_id
        self._live = (live_server_id, live_oid)

    def deployment_id(self) -> UUID:
        if not self._rows or self._host is None:
            raise SpendRefusedError("identité de l'installation absente, en base ou sur l'hôte")
        row = self._rows[-1]
        if row.deployment_id != self._host:
            raise SpendRefusedError("identité de la base différente de celle de l'hôte : copie ou restauration")
        if (row.server_id, row.database_oid) != self._live:
            raise SpendRefusedError("base restaurée ou déplacée : nouvelle identité et nouvelle autorisation exigées")
        return row.deployment_id


def compare(base: Sequence[RegisterEntry], witness: WitnessState, *, deployment_id: UUID, now: datetime) -> None:
    """Base et témoin doivent être égaux, le témoin récent et de cette installation."""
    if witness.deployment_id != deployment_id:
        raise SpendRefusedError("témoin d'une autre installation")
    if not timedelta(0) <= now - witness.published_at <= WITNESS_MAX_AGE:
        raise SpendRefusedError("témoin publié il y a plus de 26 h, ou dans le futur")
    mine, seen = tuple(base), witness.entries
    if mine == seen:
        return
    if len(mine) < len(seen) and mine == seen[: len(mine)]:
        raise SpendRefusedError("base plus courte que le témoin : restaurée ou altérée")
    if len(mine) > len(seen) and mine[: len(seen)] == seen:
        raise SpendRefusedError("base en avance sur le témoin : publication attendue")
    raise SpendRefusedError("base et témoin différents")
