"""Points de contrôle externes **signés** des journaux chaînés (ADR 0033, §2).

Un point de contrôle ``<seq>:<empreinte>`` dit : « l'enregistrement ``seq`` de tel flux avait cette empreinte ». Il
détecte ce que la chaîne et son ancre locales ne voient pas : la restauration d'un état antérieur complet, ou la
réécriture cohérente du journal et de son ancre. Ici il devient :

- **authentifiable** : signé Ed25519 par une clé de rôle ``ckpt-`` (domaine de signature propre, distinct des
  documents du propriétaire et des commandes) ; un point de contrôle d'origine inconnue ou altéré est refusé ;
- **protégé contre la modification** : chaque dépôt (``CheckpointSink``) est lui-même un journal chaîné, et un point
  de contrôle publié ne peut jamais reculer (séquence plus basse, ou même séquence avec une autre empreinte : refus) ;
- **indépendant du stockage contrôlé** : un dépôt placé dans, ou au-dessus de, un répertoire contrôlé est refusé ; en
  exploitation, au moins un dépôt est hors du poste (sauvegarde chiffrée hors site, notification au propriétaire).

Limites, à ne jamais présenter autrement : la clé de signature vit sur le poste du service ; celui qui la détient peut
signer un **nouveau** point de contrôle faux, mais ne peut pas modifier ceux déjà copiés hors de sa portée. La
détection vaut donc jusqu'au dernier point de contrôle sorti du poste, et pas au-delà.

**Une signature valide ne prouve pas la fraîcheur.** Un ancien point de contrôle, authentique, reste valide : restaurer
la base, le journal local et un ancien dépôt local ensemble passerait la vérification de signature. Ce qui fait foi :

- au moins un dépôt **indépendant** (``offsite``) : hors du poste, ou sur un support que le poste ne peut ni réécrire
  ni restaurer (``FreshnessPolicy.min_offsite_sinks``) ;
- la **fraîcheur** de ce dépôt : son point de contrôle le plus récent a moins de ``max_age_hours`` (horloge
  contrôlée), sinon le dépôt est « ancien » ;
- la **non-régression** : aucun flux de la base n'est plus court que le point de contrôle d'un dépôt, et un flux
  connu d'un dépôt mais absent de la base est une anomalie (base restaurée d'avant sa création).

La fenêtre de vulnérabilité est donc bornée par ``max_age_hours`` et par la publication à chaque événement critique.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final, Protocol

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from traderia.core.signing import canonical_json, public_key_from_raw
from traderia.storage.chained_log import ChainedLog, ChainIntegrityError, Checkpoint, Record, check_checkpoint

CHECKPOINT_DOMAIN: Final = b"traderia.checkpoint.v1\n"
CHECKPOINT_ROLE: Final = "ckpt"
STREAM_PATTERN: Final = re.compile(r"^[a-z0-9][a-z0-9:._\-]{2,80}$")
KEY_ID_PATTERN: Final = re.compile(r"^ckpt-[a-z0-9][a-z0-9\-]{1,40}$")
_FIELDS: Final = ("stream", "seq", "hash", "taken_at", "key_id", "signature")


class CheckpointError(Exception):
    """Point de contrôle externe refusé : le service ne doit pas reprendre (échec fermé)."""


class CheckpointSignatureError(CheckpointError):
    """Signature absente, invalide ou d'une clé inconnue."""


class CheckpointMismatchError(CheckpointError):
    """Le flux contrôlé ne contient pas l'enregistrement du point de contrôle : restauré ou réécrit."""


def _check_stream(stream: str) -> str:
    if not STREAM_PATTERN.fullmatch(stream):
        raise CheckpointError(f"nom de flux invalide : {stream!r}")
    return stream


@dataclass(frozen=True)
class SignedCheckpoint:
    stream: str
    seq: int
    hash: str
    taken_at: datetime
    key_id: str
    signature: str

    @property
    def checkpoint(self) -> Checkpoint:
        return Checkpoint(self.seq, self.hash)

    def signed_part(self) -> dict[str, Any]:
        return {
            "stream": self.stream,
            "seq": self.seq,
            "hash": self.hash,
            "taken_at": self.taken_at,
            "key_id": self.key_id,
        }

    def to_dict(self) -> dict[str, Any]:
        return {**self.signed_part(), "taken_at": self.taken_at.isoformat(), "signature": self.signature}

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> SignedCheckpoint:
        if set(data) != set(_FIELDS):
            raise CheckpointError("point de contrôle signé : champs inattendus ou manquants")
        try:
            taken_at = datetime.fromisoformat(str(data["taken_at"]))
            checkpoint = Checkpoint.parse(f"{int(data['seq'])}:{data['hash']}")
        except (TypeError, ValueError) as exc:
            raise CheckpointError("point de contrôle signé illisible") from exc
        if taken_at.tzinfo is None:
            raise CheckpointError("point de contrôle signé : instant sans fuseau")
        return cls(
            stream=_check_stream(str(data["stream"])),
            seq=checkpoint.seq,
            hash=checkpoint.hash,
            taken_at=taken_at.astimezone(UTC),
            key_id=str(data["key_id"]),
            signature=str(data["signature"]),
        )

    @classmethod
    def from_json(cls, text: str) -> SignedCheckpoint:
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise CheckpointError("point de contrôle signé illisible") from exc
        if not isinstance(data, dict):
            raise CheckpointError("point de contrôle signé illisible")
        return cls.from_dict(data)


def _signing_input(fields: Mapping[str, Any]) -> bytes:
    return CHECKPOINT_DOMAIN + canonical_json(dict(fields))


def sign_checkpoint(
    checkpoint: Checkpoint, *, stream: str, taken_at: datetime, key: Ed25519PrivateKey, key_id: str
) -> SignedCheckpoint:
    if not KEY_ID_PATTERN.fullmatch(key_id):
        raise CheckpointError(f"clé de point de contrôle attendue (ckpt-...) : {key_id!r}")
    if taken_at.tzinfo is None:
        raise CheckpointError("instant sans fuseau")
    unsigned = SignedCheckpoint(_check_stream(stream), checkpoint.seq, checkpoint.hash, taken_at, key_id, "")
    signature = key.sign(_signing_input(unsigned.signed_part()))
    return SignedCheckpoint(
        unsigned.stream,
        unsigned.seq,
        unsigned.hash,
        taken_at.astimezone(UTC),
        key_id,
        base64.b64encode(signature).decode(),
    )


def verify_checkpoint_signature(signed: SignedCheckpoint, public_keys: Mapping[str, Ed25519PublicKey]) -> Checkpoint:
    key = public_keys.get(signed.key_id)
    if key is None or not KEY_ID_PATTERN.fullmatch(signed.key_id):
        raise CheckpointSignatureError(f"clé de point de contrôle inconnue : {signed.key_id}")
    try:
        key.verify(base64.b64decode(signed.signature, validate=True), _signing_input(signed.signed_part()))
    except (InvalidSignature, binascii.Error, ValueError) as exc:
        raise CheckpointSignatureError(f"signature invalide du point de contrôle {signed.stream}:{signed.seq}") from exc
    return signed.checkpoint


def load_checkpoint_public_keys(directory: Path) -> dict[str, Ed25519PublicKey]:
    """Clés publiques ``ckpt-*.pub`` (base64 de 32 octets) ; tout autre fichier ``.pub`` est refusé ici."""
    keys: dict[str, Ed25519PublicKey] = {}
    for path in sorted(directory.glob("*.pub")):
        key_id = path.stem
        if not KEY_ID_PATTERN.fullmatch(key_id):
            raise CheckpointError(f"{path.name} : clé de point de contrôle attendue (ckpt-...)")
        try:
            keys[key_id] = public_key_from_raw(
                base64.b64decode(path.read_text(encoding="ascii").strip(), validate=True)
            )
        except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
            raise CheckpointError(f"{path.name} : clé publique illisible") from exc
    return keys


def _raw(key: Ed25519PublicKey) -> bytes:
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat  # noqa: PLC0415

    return key.public_bytes(Encoding.Raw, PublicFormat.Raw)


def ensure_distinct_keys(
    checkpoint_keys: Mapping[str, Ed25519PublicKey], signer_keys: Mapping[str, Ed25519PublicKey]
) -> None:
    """Une clé de point de contrôle n'est jamais la clé du propriétaire ni celle de la porte statistique (et
    réciproquement) : mêmes octets publics = refus, quel que soit le nom du fichier."""
    signers = {_raw(key): key_id for key_id, key in signer_keys.items()}
    for key_id, key in checkpoint_keys.items():
        other = signers.get(_raw(key))
        if other is not None:
            raise CheckpointError(f"{key_id} : même clé que {other} ; une clé de point de contrôle doit être distincte")


def public_key_text(key: Ed25519PrivateKey) -> str:
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat  # noqa: PLC0415

    return base64.b64encode(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()


def private_key_from_secret(secret_text: str) -> Ed25519PrivateKey:
    """Clé privée de point de contrôle conservée dans le coffre du service (base64 des 32 octets bruts)."""
    try:
        return Ed25519PrivateKey.from_private_bytes(base64.b64decode(secret_text, validate=True))
    except (binascii.Error, ValueError) as exc:
        raise CheckpointError("clé de point de contrôle du coffre illisible") from exc


def private_key_to_secret(key: Ed25519PrivateKey) -> str:
    from cryptography.hazmat.primitives.serialization import (  # noqa: PLC0415
        Encoding,
        NoEncryption,
        PrivateFormat,
    )

    return base64.b64encode(key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())).decode()


class CheckpointSink(Protocol):
    """Dépôt de points de contrôle, indépendant du stockage contrôlé. ``offsite`` : hors de portée du poste qui
    écrit la base (dépôt de référence pour la fraîcheur)."""

    name: str
    offsite: bool

    def publish(self, signed: SignedCheckpoint) -> None: ...

    def latest(self, stream: str) -> SignedCheckpoint | None: ...

    def streams(self) -> list[str]: ...


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
    except ValueError:
        return False
    return True


class DirectoryCheckpointSink:
    """Dépôt dans un répertoire **distinct** du stockage contrôlé (autre volume, support amovible, partage de
    sauvegarde). Chaque flux a son journal chaîné ``<flux>.checkpoints.jsonl`` ; un point de contrôle ne recule
    jamais."""

    def __init__(self, directory: Path, *, controlled: Sequence[Path], offsite: bool = False) -> None:
        resolved = Path(os.path.abspath(directory))
        for path in controlled:
            other = Path(os.path.abspath(path))
            if _inside(resolved, other) or _inside(other, resolved):
                raise CheckpointError(
                    f"dépôt de points de contrôle non indépendant : {resolved} et {other} se recouvrent"
                )
        self._dir = resolved
        self.name = f"dir:{resolved}"
        self.offsite = offsite

    def _log(self, stream: str) -> ChainedLog:
        return ChainedLog(self._dir / f"{_check_stream(stream).replace(':', '__')}.checkpoints.jsonl")

    def publish(self, signed: SignedCheckpoint) -> None:
        def build(records: Sequence[Record]) -> Mapping[str, Any]:
            if records:
                last = SignedCheckpoint.from_dict(records[-1].body)
                if signed.seq < last.seq or (signed.seq == last.seq and signed.hash != last.hash):
                    raise CheckpointMismatchError(
                        f"{signed.stream} : point de contrôle en recul ({last.seq} -> {signed.seq}) : état restauré ?"
                    )
            return signed.to_dict()

        self._log(signed.stream).append(build)

    def latest(self, stream: str) -> SignedCheckpoint | None:
        try:
            records = self._log(stream).read()
        except ChainIntegrityError as exc:
            raise CheckpointError(f"dépôt {self.name} altéré : {exc}") from exc
        return SignedCheckpoint.from_dict(records[-1].body) if records else None

    def streams(self) -> list[str]:
        suffix = ".checkpoints.jsonl"
        return sorted(p.name[: -len(suffix)].replace("__", ":") for p in self._dir.glob("*" + suffix))


def verify_against_sinks(
    records: Sequence[Record],
    *,
    stream: str,
    sinks: Sequence[CheckpointSink],
    public_keys: Mapping[str, Ed25519PublicKey],
) -> list[SignedCheckpoint]:
    """Vérifie le flux contre le dernier point de contrôle de chaque dépôt. Lève ``CheckpointError`` au moindre doute
    (signature, flux plus court, enregistrement réécrit) ; rend les points de contrôle vérifiés."""
    verified: list[SignedCheckpoint] = []
    for sink in sinks:
        signed = sink.latest(stream)
        if signed is None:
            continue
        if signed.stream != stream:
            raise CheckpointError(f"{sink.name} : point de contrôle d'un autre flux")
        checkpoint = verify_checkpoint_signature(signed, public_keys)
        try:
            check_checkpoint(records, checkpoint, stream)
        except ChainIntegrityError as exc:
            raise CheckpointMismatchError(str(exc)) from exc
        verified.append(signed)
    return verified


@dataclass(frozen=True)
class FreshnessPolicy:
    """Règle de fraîcheur (ADR 0033) : un dépôt indépendant au moins, mis à jour depuis moins de ``max_age_hours``.
    Valeurs d'exploitation dans ``config/storage/checkpoints.yaml``."""

    max_age_hours: int = 26
    min_offsite_sinks: int = 1
    max_future_skew_minutes: int = 5


def assess_freshness(
    sinks: Sequence[CheckpointSink],
    *,
    now: datetime,
    policy: FreshnessPolicy,
    public_keys: Mapping[str, Ed25519PublicKey],
) -> list[str]:
    """Problèmes de fraîcheur des dépôts de référence (liste vide : frais). Un point de contrôle n'est compté que si
    sa signature est valide ; sa date n'est crue que dans les limites de la règle."""
    problems: list[str] = []
    offsite = [sink for sink in sinks if sink.offsite]
    if len(offsite) < policy.min_offsite_sinks:
        problems.append(
            f"{len(offsite)} dépôt(s) indépendant(s) consulté(s), {policy.min_offsite_sinks} exigé(s) : "
            "fraîcheur non prouvée"
        )
    for sink in offsite:
        newest: datetime | None = None
        for stream in sink.streams():
            signed = sink.latest(stream)
            if signed is None:
                continue
            try:
                verify_checkpoint_signature(signed, public_keys)
            except CheckpointSignatureError as exc:
                problems.append(f"{sink.name} : {exc}")
                continue
            newest = signed.taken_at if newest is None else max(newest, signed.taken_at)
        if newest is None:
            problems.append(f"{sink.name} : aucun point de contrôle (dépôt vide ou absent)")
        elif newest > now + timedelta(minutes=policy.max_future_skew_minutes):
            problems.append(f"{sink.name} : point de contrôle daté dans le futur ({newest.isoformat()})")
        elif now - newest > timedelta(hours=policy.max_age_hours):
            age = (now - newest).total_seconds() / 3600
            problems.append(
                f"{sink.name} : dernier point de contrôle il y a {age:.1f} h (plus de {policy.max_age_hours} h) : "
                "dépôt ancien ou restauré"
            )
    return problems
