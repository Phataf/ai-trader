"""Erreurs de la validation statistique (jalon 2.4)."""

from __future__ import annotations


class ValidationRuleError(RuntimeError):
    """Une règle de validation serait enfreinte : fenêtre mal formée, chevauchement du segment scellé, seuil absent,
    famille élargie après coup. Jamais rattrapée pour continuer : l'expérience s'arrête et l'erreur est consignée."""


class SealedSegmentOverlapError(ValidationRuleError):
    """Une fenêtre de développement chevaucherait le segment scellé, qui ne se lit qu'une fois, à la fin."""
