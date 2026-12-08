"""Grammaire de ``ExperimentSpec.futility_rule`` (jalon 2.4), validée par le registre sans changement de contrat.

Conditions de la coordination (2026-12-07) :

- validée à l'enregistrement, refus typé (``FutilityRuleError``), un test par forme refusée ;
- **jamais de refus rétroactif** : la version applicable est celle en vigueur à ``registered_at`` ; une expérience
  enregistrée avant l'adoption de la grammaire garde sa règle en texte libre, qui n'est jamais évaluée
  automatiquement (aucun arrêt anticipé pour futilité, ce qui ne raccourcit jamais une expérience) ;
- versionnée : une version adoptée ne change plus ; une nouvelle forme fait une nouvelle version, et la version
  appliquée est consignée dans les indicateurs du résultat (``futility_grammar_version``) ;
- évaluation déterministe (``traderia.lab.validation.sequential``), jamais une interprétation de texte libre.

Version 1, deux formes exactes (espaces simples, minuscules) :

- ``none`` : aucun arrêt pour futilité ;
- ``conditional-power < P at N% min_sample effect D`` : au premier regard où au moins ``N`` % de ``min_sample`` est
  atteint, arrêt pour futilité si la puissance conditionnelle sous l'effet préenregistré ``D`` (dans l'unité de
  l'indicateur principal, par exemple en R) est inférieure à ``P``. ``0 < P <= 0.5`` ; ``10 <= N <= 90`` ; ``D > 0``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final, Literal

from traderia.core.contracts.lab import ExperimentSpec

from .errors import LabRegistryError

FUTILITY_GRAMMAR_VERSIONS: Final[dict[str, datetime]] = {"1": datetime(2026, 12, 8, tzinfo=UTC)}
"""Version -> date d'adoption. En ajout seul : une version adoptée ne se modifie ni ne se retire."""

_CONDITIONAL_POWER: Final = re.compile(
    r"conditional-power < (0\.[0-9]{1,4}) at ([0-9]{2})% min_sample effect ([0-9]{1,3}(?:\.[0-9]{1,6})?)"
)


class FutilityRuleError(LabRegistryError):
    """Règle de futilité illisible pour la grammaire en vigueur à l'enregistrement : expérience refusée."""


@dataclass(frozen=True, slots=True)
class FutilityRule:
    grammar_version: str
    kind: Literal["NONE", "CONDITIONAL_POWER"]
    threshold: float | None = None  # puissance conditionnelle en dessous de laquelle l'expérience est futile
    at_fraction: float | None = None  # part de min_sample à partir de laquelle la règle s'évalue
    effect: float | None = None  # effet préenregistré, unité de l'indicateur principal


def grammar_version_for(registered_at: datetime) -> str | None:
    """Dernière version adoptée au plus tard à ``registered_at`` ; ``None`` avant toute adoption."""
    adopted = [version for version, date in FUTILITY_GRAMMAR_VERSIONS.items() if date <= registered_at]
    return max(adopted, key=lambda version: FUTILITY_GRAMMAR_VERSIONS[version]) if adopted else None


def parse_futility_rule(text: str, grammar_version: str = "1") -> FutilityRule:
    if grammar_version != "1":
        raise FutilityRuleError(f"version de grammaire inconnue : {grammar_version}")
    if text == "none":
        return FutilityRule(grammar_version=grammar_version, kind="NONE")
    match = _CONDITIONAL_POWER.fullmatch(text)
    if match is None:
        raise FutilityRuleError(
            "règle de futilité illisible (grammaire 1) : « none » ou "
            "« conditional-power < P at N% min_sample effect D »"
        )
    threshold, percent, effect = float(match[1]), int(match[2]), float(match[3])
    if not 0.0 < threshold <= 0.5:
        raise FutilityRuleError("puissance conditionnelle de futilité dans ]0, 0.5]")
    if not 10 <= percent <= 90:
        raise FutilityRuleError("regard de futilité entre 10 % et 90 % de min_sample")
    if effect <= 0.0:
        raise FutilityRuleError("effet préenregistré strictement positif")
    return FutilityRule(
        grammar_version=grammar_version,
        kind="CONDITIONAL_POWER",
        threshold=threshold,
        at_fraction=percent / 100,
        effect=effect,
    )


def check_futility_rule(spec: ExperimentSpec) -> FutilityRule | None:
    """Règle lue selon la grammaire en vigueur à l'enregistrement ; ``None`` si aucune ne l'était (texte libre,
    jamais évalué, jamais refusé après coup)."""
    version = grammar_version_for(spec.registered_at)
    return None if version is None else parse_futility_rule(spec.futility_rule, version)
