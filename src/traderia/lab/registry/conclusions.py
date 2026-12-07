"""Conclusions refusées par le registre, au-delà des règles du contrat (lisibles et testables sans base).

Prudence des coûts d'exécution non vérifiée (coordination, 2026-12-07 ; ``docs/lab/backtest.md`` § 6) : un backtest
sur historique XM dont une valeur d'exécution est déclarée sans mesure XM_DEMO pour la juger porte
``metrics["execution_prudence"] = "UNVERIFIED"``. Il reste exploratoire : il ne conclut jamais sur les marchés
(``SUPPORTED`` pour une affirmation ``MARKET``) tant qu'il n'est pas recalculé avec une mesure.
"""

from __future__ import annotations

from typing import Final

from traderia.core.contracts.lab import ExperimentResult

UNVERIFIED_PRUDENCE: Final = "UNVERIFIED"


def conclusion_refusals(result: ExperimentResult) -> list[str]:
    """Raisons de refuser l'enregistrement de ``result`` ; vide s'il est recevable."""
    refusals = []
    prudence = result.metrics.get("execution_prudence")
    if result.claim == "MARKET" and result.decision == "SUPPORTED" and prudence == UNVERIFIED_PRUDENCE:
        refusals.append(
            "prudence des coûts d'exécution non vérifiée (aucune mesure XM) : résultat exploratoire, aucune "
            "conclusion MARKET avant un recalcul avec une mesure"
        )
    return refusals
