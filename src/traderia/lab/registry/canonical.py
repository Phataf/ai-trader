"""Forme canonique **non signée** des contrats du laboratoire : jamais une forme signée.

Elle sert aux empreintes du registre (``payload_sha256``, ``spec_sha256`` ; empreinte de spécification de stratégie
citée par une décision signée du propriétaire, ADR 0036). Les documents signés restent sur
``traderia.core.signing.canonical_json``.

Règles :
- identique à ``canonical_json`` du noyau pour tout document sans nombre flottant : clés triées, séparateurs
  compacts, UTF-8 sans échappement, chaînes NFC, décimaux, dates et UUID sous leur forme canonique ;
- un flottant fini garde sa représentation Python la plus courte qui redonne la même valeur (``repr``) ;
  ``-0.0`` devient ``0.0`` ;
- un flottant non fini est refusé ;
- un ensemble est trié selon la forme JSON de ses éléments.

Des vecteurs de référence (``tests/unit/test_lab_canonical.py``) figent les octets exacts : un changement de
représentation d'une version de Python ferait échouer les tests.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel

from traderia.core.signing import CanonicalizationError, canonical_value


def unsigned_canonical_value(value: object) -> Any:
    if isinstance(value, BaseModel):
        return unsigned_canonical_value(value.model_dump(mode="python"))
    if isinstance(value, Mapping):
        if not all(isinstance(key, str) for key in value):
            raise CanonicalizationError("clé de dictionnaire non textuelle")
        return {canonical_value(key): unsigned_canonical_value(item) for key, item in value.items()}
    if isinstance(value, list | tuple | frozenset | set):
        items = [unsigned_canonical_value(item) for item in value]
        return sorted(items, key=_dumps) if isinstance(value, frozenset | set) else items
    if isinstance(value, float) and not isinstance(value, bool):
        if not math.isfinite(value):
            raise CanonicalizationError("flottant non fini refusé")
        return 0.0 if value == 0.0 else value  # -0.0 -> 0.0
    return canonical_value(value)


def _dumps(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def unsigned_canonical_json(value: object) -> bytes:
    """Forme canonique non signée, en octets UTF-8. Jamais une forme signée."""
    return _dumps(unsigned_canonical_value(value)).encode("utf-8")


def unsigned_sha256(value: object) -> str:
    """Empreinte au registre (``payload_sha256``) d'un contrat du laboratoire. Jamais une empreinte de signature."""
    return hashlib.sha256(unsigned_canonical_json(value)).hexdigest()


def spec_digest(spec: BaseModel) -> str:
    """``spec_sha256`` d'une spécification d'expérience : empreinte de sa forme canonique non signée, sans ce champ."""
    document = unsigned_canonical_value(spec)
    document.pop("spec_sha256", None)
    return hashlib.sha256(_dumps(document).encode("utf-8")).hexdigest()
