"""Racine de composition du producteur de stratégie, en simulation seulement (ADR 0044, amendement 1).

Elle assemble la stratégie, les barres d'un jeu ``SIMULATED`` et le dépôt des intentions sous ``tia_strategy``.
Adaptateurs seulement : aucun seuil, aucune règle, aucun secret. Elle n'atteint ni le contrôle, ni le connecteur, ni le
coffre-fort.
"""

from __future__ import annotations

from .producer import main, open_producer, run

__all__ = ["main", "open_producer", "run"]
