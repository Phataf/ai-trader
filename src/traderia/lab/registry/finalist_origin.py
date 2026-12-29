"""Origine d'une finaliste : qui l'a écrite ou réglée, avec quel modèle d'IA, et jusqu'où ce modèle connaît le marché.

Décision du propriétaire : des jours scellés **passés** prouvent moins que des jours à venir, car l'auteur ou le modèle
a pu les connaître. Chaque finaliste porte donc une note d'origine, présentée au propriétaire avant toute ouverture.

- **Où** : un fichier YAML par version, ``research/finalists/<stratégie>-<version>.yaml``, relu dans une PR. Aucun
  contrat figé ne change : ni ``StrategySpec``, ni ``ExperimentSpec``. La décision d'ouverture citera l'empreinte du
  fichier.
- **Inconnu** : une valeur inconnue s'écrit ``inconnue``, jamais une supposition. Elle se lit, mais ``opening_refusals``
  refuse alors l'ouverture. ``aucun`` dit qu'aucun modèle n'a servi : c'est une affirmation, pas une ignorance.
  Toute autre façon d'écrire l'un ou l'autre est refusée à la lecture, comme une preuve absente.
- **Connu mais tardif** : ``opening_refusals`` ne regarde pas la date. ``sealed_opening_refusals`` refuse un segment
  scellé dès qu'une étape vient d'un modèle dont les connaissances en atteignent le premier jour.
- **Changée depuis sa note** : la note porte l'empreinte du code et celle des réglages. Absente ou différente de la
  stratégie jugée, elle interdit l'ouverture. Une nouvelle version demande donc une nouvelle note.
- **Mois seul** : si le fournisseur ne donne que le mois de fin des connaissances, en écrire le **dernier** jour.

Limite : la note est une déclaration relue, elle ne prouve pas ce que l'auteur a vu ; une étape oubliée dans une note
neuve ne se voit qu'à la relecture. Aucun chemin d'ouverture n'existe encore ; celui qui viendra devra appeler
``sealed_opening_refusals`` pour chaque finaliste."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Final, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from traderia.core.contracts.base import Sha256Hex, Slug, Version
from traderia.core.contracts.orders import StrategyRef
from traderia.lab.research_period import FIRST_SEALED, SECOND_SEALED_START

from .errors import LabRegistryError

UNKNOWN: Final = "inconnue"
NO_MODEL: Final = "aucun"
_UNKNOWN_WORDS: Final = ("inconnu", "inconnue", "unknown")
_NOTHING: Final = ("aucun", "aucune", "none")

Text = Annotated[str, Field(min_length=1, max_length=300)]


def _words(text: str) -> str:
    return " ".join(text.casefold().split())


class FinalistOriginError(LabRegistryError):
    """Note d'origine absente, illisible ou d'une autre version."""


class OriginStep(BaseModel):
    """Une écriture ou un réglage. ``model`` : identifiant exact du modèle, ``aucun`` ou ``inconnue``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    work: Literal["WRITTEN", "TUNED"]
    author: Literal["OWNER", "DEVELOPER", "LAB_AGENT", "inconnue"]
    done_on: date | Literal["inconnue"]
    model: Annotated[str, Field(min_length=1, max_length=120)]
    knowledge_cutoff: date | Literal["aucun", "inconnue"]
    evidence: Text  # commit, page officielle du fournisseur, ou réponse du propriétaire

    @field_validator("model")
    @classmethod
    def _one_way_to_say_unknown(cls, text: str) -> str:
        words = _words(text)
        if not words or (text != UNKNOWN and any(word in words for word in _UNKNOWN_WORDS)):
            raise ValueError(f"modèle non connu : écrire exactement « {UNKNOWN} »")
        if text != NO_MODEL and words in _NOTHING:
            raise ValueError(f"sans modèle : écrire exactement « {NO_MODEL} »")
        return text

    @field_validator("evidence")
    @classmethod
    def _evidence_is_given(cls, text: str) -> str:
        words = _words(text)
        if not words or words in _UNKNOWN_WORDS or words in _NOTHING:
            raise ValueError("preuve absente")
        return text

    @model_validator(mode="after")
    def _model_and_cutoff_agree(self) -> Self:
        if (self.model == NO_MODEL) != (self.knowledge_cutoff == NO_MODEL):
            raise ValueError("« aucun » vaut pour le modèle et pour sa date, ou pour aucun des deux")
        if self.model == UNKNOWN and self.knowledge_cutoff != UNKNOWN:
            raise ValueError("modèle inconnu : la date de ses connaissances l'est aussi")
        if self.author == "LAB_AGENT" and self.model == NO_MODEL:
            raise ValueError("cet agent est une IA : son modèle s'écrit, ou « inconnue »")
        return self

    @property
    def unknown_fields(self) -> tuple[str, ...]:
        values = {
            "auteur": self.author,
            "date": self.done_on,
            "modèle": self.model,
            "fin des connaissances": self.knowledge_cutoff,
        }
        return tuple(name for name, value in values.items() if value == UNKNOWN)


class FinalistOrigin(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    strategy_id: Slug
    strategy_version: Version
    artifact_sha256: Sha256Hex | None = None  # code de la stratégie (``StrategyRef``) ; None interdit l'ouverture
    config_sha256: Sha256Hex | None = None  # ses réglages, même règle
    steps: Annotated[tuple[OriginStep, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def _written_first(self) -> Self:
        if self.steps[0].work != "WRITTEN":
            raise ValueError("la première étape dit qui a écrit la stratégie")
        return self


def load_finalist_origin(path: Path) -> FinalistOrigin:
    try:
        return FinalistOrigin.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeError, yaml.YAMLError, ValidationError) as error:
        raise FinalistOriginError(f"note d'origine illisible : {path.name} ({type(error).__name__})") from error


def opening_refusals(origin: FinalistOrigin | None, *, strategy_id: str, strategy_version: str) -> tuple[str, ...]:
    """Raisons d'interdire l'ouverture d'un scellé pour cette version ; vide si sa note est complète."""
    name = f"finaliste {strategy_id} {strategy_version}"
    if origin is None:
        return (f"{name} : note d'origine absente",)
    if (origin.strategy_id, origin.strategy_version) != (strategy_id, strategy_version):
        return (f"{name} : note d'origine d'une autre version",)
    return tuple(
        f"{name} : étape {number}, {field} inconnue"
        for number, step in enumerate(origin.steps, start=1)
        for field in step.unknown_fields
    )


def sealed_opening_refusals(
    origin: FinalistOrigin | None, *, strategy: StrategyRef, start: datetime, end: datetime
) -> tuple[str, ...]:
    """Raisons d'interdire l'ouverture des jours scellés ``[start, end)`` à cette stratégie ; vide si elle est permise.

    Le segment se déduit des dates : une période qui commence avant le second suit la règle du premier, même si elle
    déborde sur le second. Toute étape compte, écriture comprise, contre le premier jour de ce segment."""
    name = f"finaliste {strategy.strategy_id} {strategy.strategy_version}"
    refusals = list(
        opening_refusals(origin, strategy_id=strategy.strategy_id, strategy_version=strategy.strategy_version)
    )
    first_start, first_end = FIRST_SEALED
    if end <= start or start < first_start or first_end <= start < SECOND_SEALED_START:
        refusals.append(f"{name} : période hors des segments scellés, vide ou à l'envers")
    if origin is None or (origin.strategy_id, origin.strategy_version) != (
        strategy.strategy_id,
        strategy.strategy_version,
    ):
        return tuple(refusals)
    for what, noted, judged in (
        ("code", origin.artifact_sha256, strategy.artifact_sha256),
        ("réglages", origin.config_sha256, strategy.config_sha256),
    ):
        if noted is None:
            refusals.append(f"{name} : empreinte absente de la note ({what})")
        elif noted != judged:
            refusals.append(f"{name} : stratégie changée depuis sa note ({what})")
    first_day, second_day = first_start.date(), SECOND_SEALED_START.date()
    limit = first_day if start < SECOND_SEALED_START else second_day
    refusals += [
        f"{name} : étape {number}, modèle qui connaît le marché jusqu'au {step.knowledge_cutoff:%Y-%m-%d} ; "
        + ("second segment seulement" if step.knowledge_cutoff < second_day else "aucun des deux segments")
        for number, step in enumerate(origin.steps, start=1)
        if isinstance(step.knowledge_cutoff, date) and step.knowledge_cutoff >= limit
    ]
    return tuple(refusals)
