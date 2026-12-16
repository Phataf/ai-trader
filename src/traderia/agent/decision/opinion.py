"""Formulaire d'avis d'un modèle expert, et son contrôle (approche hybride, jalon 3.6).

Un avis n'est pas une décision : il confirme ou écarte des options **déjà proposées** par des stratégies. Le formulaire
n'a ni taille, ni levier, ni prix, ni sens, ni compte, ni ordre. Un champ inconnu, une option inventée ou un fait absent
de l'instantané fait rejeter l'avis **en entier** ; le moteur s'abstient alors. Rien n'est réparé.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import AfterValidator, Field, ValidationError, model_validator

from traderia.core.contracts.base import ContractModel, Probability, Slug

OPINION_SCHEMA_ID = "expert-opinion-v1"
MAX_OPINION_CHARS = 20_000


def _printable(value: str) -> str:
    if any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in value):
        raise ValueError("caractère de contrôle ou invisible")
    return value


Reason = Annotated[str, Field(min_length=1, max_length=300), AfterValidator(_printable)]


class OptionOpinion(ContractModel):
    option_id: Slug
    verdict: Literal["SUPPORT", "REJECT"]
    win_probability: Probability  # non calibrée : elle peut écarter une option, jamais augmenter un risque
    reason: Reason
    cited_fact_ids: Annotated[tuple[UUID, ...], Field(max_length=30)] = ()

    @model_validator(mode="after")
    def _coherence(self) -> OptionOpinion:
        if self.verdict == "SUPPORT" and not self.cited_fact_ids:
            raise ValueError("un avis favorable cite au moins un fait")
        if len(set(self.cited_fact_ids)) != len(self.cited_fact_ids):
            raise ValueError("fait cité deux fois")
        return self


class ExpertOpinion(ContractModel):
    options: Annotated[tuple[OptionOpinion, ...], Field(max_length=20)]
    uncertainties: Annotated[tuple[Reason, ...], Field(max_length=10)] = ()
    needs_human: bool = False

    @model_validator(mode="after")
    def _coherence(self) -> ExpertOpinion:
        ids = [o.option_id for o in self.options]
        if len(set(ids)) != len(ids):
            raise ValueError("option jugée deux fois")
        return self


OpinionFailureKind = Literal["UNAVAILABLE", "BUDGET_EXHAUSTED", "INVALID", "INVENTED_FACT", "UNKNOWN_OPTION"]


@dataclass(frozen=True, slots=True)
class OpinionFailure:
    """Avis absent ou refusé. Ne cite jamais le texte reçu, qui peut recopier un contenu externe."""

    kind: OpinionFailureKind


type OpinionOutcome = ExpertOpinion | OpinionFailure


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("clé répétée")
    return result


def _no_constant(_: str) -> Any:
    raise ValueError("nombre non fini")


def read_opinion(text: str, *, option_ids: Iterable[str], fact_ids: Iterable[UUID]) -> OpinionOutcome:
    """Lit la réponse brute d'un modèle : un seul objet JSON, conforme en entier, ou un refus motivé."""
    if len(text) > MAX_OPINION_CHARS:
        return OpinionFailure("INVALID")
    try:
        # relecture stricte avant Pydantic, qui garderait en silence la dernière de deux clés identiques
        json.loads(text, object_pairs_hook=_no_duplicates, parse_constant=_no_constant)
        opinion = ExpertOpinion.model_validate_json(text)
    except (ValidationError, ValueError, RecursionError):
        return OpinionFailure("INVALID")
    return check_opinion(opinion, option_ids=option_ids, fact_ids=fact_ids)


def check_opinion(opinion: ExpertOpinion, *, option_ids: Iterable[str], fact_ids: Iterable[UUID]) -> OpinionOutcome:
    if not {o.option_id for o in opinion.options} <= set(option_ids):
        return OpinionFailure("UNKNOWN_OPTION")
    if not {f for o in opinion.options for f in o.cited_fact_ids} <= set(fact_ids):
        return OpinionFailure("INVENTED_FACT")
    return opinion
