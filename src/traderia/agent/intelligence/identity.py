"""Identifiant déterministe d'un fait : même contenu, même identifiant, pour qu'un rejeu soit comparable.

``fact_id = uuid5(FACT_NAMESPACE, empreinte)``. L'empreinte couvre un domaine, une version de règle et la forme
canonique de **tout** le fait, sauf ``fact_id`` et ``conflicts_with``. Deux faits en conflit se citent l'un l'autre ;
leurs identifiants seraient circulaires. On calcule donc d'abord l'empreinte de chacun sans le conflit, puis
l'identifiant final avec les empreintes triées des faits opposés.

Forme canonique : clés triées, texte en NFC, décimaux sans zéros inutiles, instants en UTC à la microseconde, types
marqués (un décimal n'égale jamais un texte). Un flottant est refusé : son écriture dépend du calcul.

``uuid5`` ne garde que 122 bits : une collision est improbable, pas impossible. ``check_identities`` compare donc les
contenus, et un identifiant porté par deux contenus différents est une erreur, jamais un doublon écarté en silence.

Exception décidée par le propriétaire le 2026-12-13 à la convention ``uuid7()`` : elle ne vaut que pour les faits.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Final
from uuid import UUID, uuid5

from traderia.core.contracts.intelligence import IntelligenceFact

FACT_NAMESPACE: Final = UUID("37621448-75e7-5673-8ea0-474bd35ef1b7")  # fixe : le changer change tous les identifiants
FACT_DOMAIN: Final = "traderia.intelligence.fact"
FACT_RULE_VERSION: Final = 1  # à augmenter si la forme canonique change
_PLACEHOLDER: Final = UUID(int=0)


class FactIdentityError(ValueError):
    """Contenu impossible à mettre sous forme canonique, ou identifiant qui ne correspond pas au contenu."""


def decimal_text(value: Decimal) -> str:
    """Écriture unique d'un décimal : ni exposant, ni zéro final, ni zéro négatif."""
    if not value.is_finite():
        raise FactIdentityError("décimal non fini")
    if value == 0:
        return "0"
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _canonical(value: Any) -> Any:  # noqa: PLR0911 - une sortie par type
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, Enum):
        return _canonical(value.value)
    if isinstance(value, str):
        return unicodedata.normalize("NFC", value)
    if isinstance(value, int):
        return value
    if isinstance(value, Decimal):
        return {"$decimal": decimal_text(value)}
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise FactIdentityError("instant sans fuseau")
        return {"$instant": value.astimezone(UTC).isoformat(timespec="microseconds")}
    if isinstance(value, date):
        return {"$date": value.isoformat()}
    if isinstance(value, UUID):
        return {"$uuid": str(value)}
    if isinstance(value, Mapping):
        return _canonical_mapping(value)
    if isinstance(value, Sequence):
        return [_canonical(v) for v in value]
    raise FactIdentityError(f"type sans forme canonique : {type(value).__name__}")


def _canonical_mapping(value: Mapping[Any, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, item in value.items():
        if not isinstance(key, str) or key.startswith("$"):
            raise FactIdentityError("clé de valeur réservée ou non textuelle")
        name = unicodedata.normalize("NFC", key)
        if name in result:
            raise FactIdentityError("deux clés identiques après normalisation")
        result[name] = _canonical(item)
    return result


def canonical_bytes(value: Any) -> bytes:
    return json.dumps(_canonical(value), sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def evidence_digest(fact: IntelligenceFact) -> str:
    """Empreinte du fait sans son identifiant ni les faits opposés."""
    content = fact.model_dump(mode="python", exclude={"fact_id", "conflicts_with"})
    content["source_refs"] = sorted(content["source_refs"])
    content["derived_from"] = sorted(content["derived_from"], key=str)
    return hashlib.sha256(canonical_bytes([FACT_DOMAIN, FACT_RULE_VERSION, content])).hexdigest()


def _identifier(digest: str, opposed: Iterable[str]) -> UUID:
    return uuid5(FACT_NAMESPACE, "|".join([digest, *sorted(opposed)]))


def make_fact(**fields: Any) -> IntelligenceFact:
    """Construit un fait sans conflit et lui donne son identifiant."""
    if "fact_id" in fields or fields.get("conflicts_with"):
        raise FactIdentityError("identifiant et conflits sont calculés, jamais fournis")
    draft = IntelligenceFact(fact_id=_PLACEHOLDER, **fields)
    return draft.model_copy(update={"fact_id": _identifier(evidence_digest(draft), ())})


def make_conflict(group: Sequence[Mapping[str, Any]], reason: str) -> tuple[IntelligenceFact, ...]:
    """Faits en désaccord : chacun cite tous les autres et garde sa valeur ; aucun n'est choisi."""
    if len(group) < 2:
        raise FactIdentityError("un conflit oppose au moins deux faits")
    # ``conflicts_with`` est obligatoire dès qu'un fait est en conflit : valeur provisoire, jamais rendue
    other = UUID(int=1)
    drafts = [
        IntelligenceFact(
            fact_id=_PLACEHOLDER, **{**fields, "status": "CONFLICTING", "reason": reason, "conflicts_with": (other,)}
        )
        for fields in group
    ]
    digests = [evidence_digest(d) for d in drafts]
    if len(set(digests)) != len(digests):
        raise FactIdentityError("un fait ne s'oppose pas à lui-même")
    ids = [_identifier(d, (o for o in digests if o != d)) for d in digests]
    return tuple(
        IntelligenceFact(
            **{
                **draft.model_dump(mode="python"),
                "fact_id": fact_id,
                "conflicts_with": tuple(sorted((i for i in ids if i != fact_id), key=str)),
            }
        )
        for draft, fact_id in zip(drafts, ids, strict=True)
    )


def check_identities(facts: Iterable[IntelligenceFact]) -> tuple[IntelligenceFact, ...]:
    """Vérifie chaque identifiant contre le contenu et réunit les faits strictement identiques."""
    unique: dict[UUID, IntelligenceFact] = {}
    for fact in facts:
        known = unique.setdefault(fact.fact_id, fact)
        if known != fact:
            raise FactIdentityError(f"un identifiant pour deux contenus : {fact.fact_id}")
    digests = {fact_id: evidence_digest(fact) for fact_id, fact in unique.items()}
    for fact_id, fact in unique.items():
        absent = [c for c in fact.conflicts_with if c not in digests]
        if absent:
            raise FactIdentityError("un fait en conflit cite un fait absent")
        if _identifier(digests[fact_id], (digests[c] for c in fact.conflicts_with)) != fact_id:
            raise FactIdentityError(f"l'identifiant ne correspond pas au contenu : {fact_id}")
    return tuple(unique.values())
