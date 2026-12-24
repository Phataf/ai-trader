"""Déclaration du témoin aléatoire avant l'essai (critère R7, version 2 des seuils).

Le témoin doit être écrit dans la spécification avant l'essai, pas choisi après. ``ExperimentSpec`` (contrat figé,
ADR 0035) n'a pas de champ pour lui : solution intérimaire, une **ligne unique** de ``failure_criteria``, champ scellé
par ``spec_sha256`` à l'enregistrement ::

    R7 témoin : {"lookback": 20, "probability": "0.05", "stop_ranges": "2", "target_ranges": "2", "timeframe": "M15"}

Format fermé : la ligne commence exactement par ``R7 témoin : `` ; le reste est un objet JSON strict, sans clé en
double, inconnue ou manquante ; ``lookback`` entier d'au moins 1 ; ``probability``, ``stop_ranges`` et
``target_ranges`` en texte décimal simple (``target_ranges`` peut valoir ``null``) ; ``timeframe`` une unité connue.
Toute autre forme est refusée (``ValidationRuleError``), et le critère R7 rejette : jamais une lecture approximative.

**Forme structurée (ADR 0047)** : ``ExperimentSpec.random_witness`` (``RandomWitnessDeclaration``), scellée de même.
``read_witness_declaration`` applique les règles de lecture de l'ADR : champ seul, il fait foi ; ligne seule, elle
fait foi pendant le développement ; les deux, elles doivent donner la même configuration du témoin, sinon R7 rejette
(``WITNESS_DECLARED_TWICE``) ; aucune, R7 rejette (paramètres absents). La forme lue (``WitnessForm``) est consignée
par la décision d'exploration.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Final, Literal, get_args

from traderia.core.contracts.lab import ExperimentSpec, RandomWitnessDeclaration
from traderia.core.contracts.market import Timeframe

from .errors import ValidationRuleError

WITNESS_DECLARATION_PREFIX: Final = "R7 témoin : "
_MARKER: Final = "R7 témoin"
_KEYS: Final = frozenset({"lookback", "probability", "stop_ranges", "target_ranges", "timeframe"})
_DECIMAL: Final = re.compile(r"[0-9]+(\.[0-9]+)?")
_TIMEFRAMES: Final = frozenset(get_args(Timeframe))
WITNESS_DECLARED_TWICE: Final = "témoin déclaré deux fois différemment (random_witness et failure_criteria)"

WitnessForm = Literal["random_witness", "failure_criteria"]


@dataclass(frozen=True, slots=True)
class DeclaredWitness:
    """Paramètres du témoin aléatoire écrits avant l'essai."""

    timeframe: Timeframe
    lookback: int
    probability: Decimal
    stop_ranges: Decimal
    target_ranges: Decimal | None

    def config(self) -> dict[str, str]:
        """Forme comparée par R7 : celle de la configuration d'un ``RandomWitness`` construit avec ces paramètres."""
        return witness_config_strings(
            {
                "timeframe": self.timeframe,
                "probability": repr(float(self.probability)),
                "lookback": self.lookback,
                "stop_ranges": str(self.stop_ranges),
                "target_ranges": None if self.target_ranges is None else str(self.target_ranges),
            }
        )


class WitnessDeclarationMissingError(ValidationRuleError):
    """Aucune ligne « R7 témoin » : le témoin n'a pas été déclaré (R7 rejette, raison « absents »)."""


def witness_config_strings(config: Mapping[str, str | int | None]) -> dict[str, str]:
    """Configuration d'un témoin en textes comparables : ``None`` devient ``null``, un entier son écriture décimale."""
    result: dict[str, str] = {}
    for key, value in config.items():
        result[key] = "null" if value is None else str(value)
    return result


def _refuse(reason: str) -> ValidationRuleError:
    return ValidationRuleError(f"déclaration du témoin : {reason}")


def _no_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    keys = [key for key, _ in pairs]
    if len(set(keys)) != len(keys):
        raise _refuse("clé en double")
    return dict(pairs)


def _no_constant(name: str) -> object:
    raise _refuse(f"constante JSON {name} refusée")


def _decimal(data: Mapping[str, object], key: str, *, nullable: bool = False) -> Decimal | None:
    value = data[key]
    if value is None and nullable:
        return None
    if not isinstance(value, str) or not _DECIMAL.fullmatch(value):
        raise _refuse(f"{key} : texte décimal simple attendu")
    number = Decimal(value)
    if number <= 0:
        raise _refuse(f"{key} : strictement positif")
    return number


def parse_witness_declaration(failure_criteria: str) -> DeclaredWitness:
    """La déclaration du témoin, lue dans ``failure_criteria`` ; refusée hors du format fermé."""
    lines = [line for line in failure_criteria.splitlines() if _MARKER in line]
    if not lines:
        raise WitnessDeclarationMissingError("déclaration du témoin : ligne « R7 témoin » absente de failure_criteria")
    if len(lines) != 1:
        raise _refuse(f"{len(lines)} lignes « R7 témoin », une seule attendue")
    (line,) = lines
    if not line.startswith(WITNESS_DECLARATION_PREFIX):
        raise _refuse(f"la ligne commence exactement par « {WITNESS_DECLARATION_PREFIX} »")
    try:
        data = json.loads(
            line[len(WITNESS_DECLARATION_PREFIX) :],
            object_pairs_hook=_no_duplicates,
            parse_constant=_no_constant,
        )
    except json.JSONDecodeError as error:
        raise _refuse(f"JSON illisible ({error.msg})") from error
    if not isinstance(data, dict):
        raise _refuse("un objet JSON attendu")
    unknown, missing = set(data) - _KEYS, _KEYS - set(data)
    if unknown:
        raise _refuse(f"clé inconnue {', '.join(sorted(unknown))}")
    if missing:
        raise _refuse(f"clé manquante {', '.join(sorted(missing))}")
    lookback = data["lookback"]
    if isinstance(lookback, bool) or not isinstance(lookback, int) or lookback < 1:
        raise _refuse("lookback : entier d'au moins 1")
    timeframe = data["timeframe"]
    if not isinstance(timeframe, str) or timeframe not in _TIMEFRAMES:
        raise _refuse("timeframe : unité inconnue")
    probability = _decimal(data, "probability")
    stop_ranges = _decimal(data, "stop_ranges")
    if probability is None or stop_ranges is None:  # exclu par _decimal ; garde pour mypy
        raise _refuse("valeur absente")
    if probability > 1:
        raise _refuse("probability : au plus 1")
    return DeclaredWitness(
        timeframe=timeframe,  # type: ignore[arg-type]  # vérifiée dans _TIMEFRAMES
        lookback=lookback,
        probability=probability,
        stop_ranges=stop_ranges,
        target_ranges=_decimal(data, "target_ranges", nullable=True),
    )


def declared_witness(declaration: RandomWitnessDeclaration) -> DeclaredWitness:
    """Les paramètres de la forme structurée : même configuration que la ligne qui porterait les mêmes valeurs."""
    return DeclaredWitness(
        timeframe=declaration.timeframe,
        lookback=declaration.lookback,
        probability=declaration.probability,
        stop_ranges=declaration.stop_ranges,
        target_ranges=declaration.target_ranges,
    )


@dataclass(frozen=True, slots=True)
class WitnessReading:
    """Lecture de la déclaration du témoin pour R7 : sa configuration, ou la raison qui la rend illisible.
    ``config`` et ``problem`` vides ensemble : aucune déclaration (R7 rejette, paramètres absents)."""

    config: dict[str, str] | None
    problem: str | None
    form: WitnessForm | None


def read_witness_declaration(spec: ExperimentSpec) -> WitnessReading:
    """Règles de lecture de R7 de l'ADR 0047 (§ 5), en exploration."""
    structured = None if spec.random_witness is None else declared_witness(spec.random_witness).config()
    try:
        line: dict[str, str] | None = parse_witness_declaration(spec.failure_criteria).config()
    except WitnessDeclarationMissingError:
        line = None
    except ValidationRuleError as error:
        return WitnessReading(config=None, problem=str(error), form=None)
    if structured is None:
        return WitnessReading(config=line, problem=None, form=None if line is None else "failure_criteria")
    if line is not None and line != structured:
        return WitnessReading(config=None, problem=WITNESS_DECLARED_TWICE, form=None)
    return WitnessReading(config=structured, problem=None, form="random_witness")


__all__ = [
    "WITNESS_DECLARATION_PREFIX",
    "WITNESS_DECLARED_TWICE",
    "DeclaredWitness",
    "WitnessDeclarationMissingError",
    "WitnessForm",
    "WitnessReading",
    "declared_witness",
    "parse_witness_declaration",
    "read_witness_declaration",
    "witness_config_strings",
]
