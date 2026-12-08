"""Lecture des configurations YAML sans secret et des clés publiques Ed25519 (jalon 1.1, étape 4).

Le YAML se lit avec un chargeur sûr qui refuse en plus les clés en double (une clé répétée masquerait une valeur
relue par un humain). Toute configuration invalide lève ``ConfigError`` : le service refuse de démarrer.
"""

from __future__ import annotations

import base64
import binascii
import re
from pathlib import Path
from typing import Any, Final

import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import BaseModel, ValidationError

from traderia.core.contracts import EvaluationWindows
from traderia.core.contracts.documents import SIGNER_ROLE_BY_DOC_TYPE
from traderia.core.signing import public_key_from_raw

KEY_ID_PATTERN: Final = re.compile(r"^[a-z0-9][a-z0-9\-]{2,40}$")
SIGNER_ROLES: Final = frozenset(SIGNER_ROLE_BY_DOC_TYPE.values())


class ConfigError(Exception):
    """Configuration absente, illisible ou non conforme : démarrage refusé."""


class _StrictSafeLoader(yaml.SafeLoader):
    pass


def _mapping_without_duplicates(loader: _StrictSafeLoader, node: yaml.MappingNode, deep: bool = False) -> Any:
    seen: set[object] = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in seen:
            raise ConfigError(f"clé en double « {key} » (ligne {key_node.start_mark.line + 1})")
        seen.add(key)
    return loader.construct_mapping(node, deep=deep)


_StrictSafeLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping_without_duplicates)


def read_yaml(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"{path} : illisible ({exc.strerror})") from exc
    return parse_yaml(text, origin=str(path))


def parse_yaml(text: str, *, origin: str) -> dict[str, Any]:
    """Même lecture que ``read_yaml`` sur un texte déjà lu : pour vérifier et analyser les mêmes octets, sans seconde
    ouverture du fichier. ``origin`` nomme la source dans les messages d'erreur."""
    try:
        data = yaml.load(text, Loader=_StrictSafeLoader)  # noqa: S506 - chargeur sûr
    except yaml.YAMLError as exc:
        raise ConfigError(f"{origin} : YAML invalide") from exc
    except ConfigError as exc:
        raise ConfigError(f"{origin} : {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{origin} : une correspondance (clé: valeur) est attendue")
    return data


def load_yaml_model[M: BaseModel](path: Path, model_type: type[M]) -> M:
    data = read_yaml(path)
    try:
        return model_type.model_validate(data)
    except ValidationError as exc:
        fields = ", ".join(".".join(str(p) for p in err["loc"]) or "<racine>" for err in exc.errors())
        raise ConfigError(f"{path} : non conforme à {model_type.__name__} ({fields})") from exc


def load_evaluation_windows(path: Path) -> EvaluationWindows:
    """Fenêtres d'évaluation (ADR 0020) ; une valeur sous son plancher est refusée au chargement (AC1-32)."""
    return load_yaml_model(path, EvaluationWindows)


def load_public_keys(directory: Path) -> dict[str, Ed25519PublicKey]:
    """Clés publiques ``<key_id>.pub`` : base64 des 32 octets bruts. Le nom du fichier est l'identifiant de la clé ;
    son préfixe nomme le rôle du signataire (``owner-``, ``gate-``)."""
    keys: dict[str, Ed25519PublicKey] = {}
    for path in sorted(directory.glob("*.pub")):
        key_id = path.stem
        if not KEY_ID_PATTERN.fullmatch(key_id):
            raise ConfigError(f"{path.name} : identifiant de clé invalide")
        if key_id.split("-", 1)[0] not in SIGNER_ROLES:
            raise ConfigError(f"{path.name} : rôle de signataire inconnu (attendu : {', '.join(sorted(SIGNER_ROLES))})")
        try:
            raw = base64.b64decode(path.read_text(encoding="ascii").strip(), validate=True)
        except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
            raise ConfigError(f"{path.name} : clé publique illisible") from exc
        if len(raw) != 32:
            raise ConfigError(f"{path.name} : une clé publique Ed25519 fait 32 octets")
        keys[key_id] = public_key_from_raw(raw)
    if not keys:
        raise ConfigError(f"{directory} : aucune clé publique")
    return keys
