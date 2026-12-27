"""Conclusions refusées par le registre, au-delà des règles du contrat (lisibles et testables sans base).

Prudence des coûts d'exécution non vérifiée (coordination, 2026-12-07 ; ``docs/lab/backtest.md`` § 6) : un backtest
sur historique XM dont une valeur d'exécution est déclarée sans mesure XM_DEMO pour la juger porte
``metrics["execution_prudence"] = "UNVERIFIED"``. Il reste exploratoire :

- il ne conclut jamais sur les marchés (``SUPPORTED`` ou ``NOT_SUPPORTED`` pour une affirmation ``MARKET``) tant
  qu'il n'est pas recalculé avec une mesure (``conclusion_refusals``) ; la base l'impose aussi (migration 0006) ;
- il ne fonde ni une connaissance ``MARKET`` confirmée ni un modèle de régime validé : chaque expérience citée a au
  moins un résultat non invalidé, ``SUPPORTED`` et de prudence justifiée (``knowledge_refusals``,
  ``regime_refusals``). La base applique la même définition (migration 0010, ``lab.has_standing_support``).

**Prudence de preuve** (jalon 2.4, resserrement) : la prudence se justifie par le type de preuve, jamais par la seule
étiquette. Un résultat ne sert de preuve que si le couple (``execution_prudence``, ``execution_costs``) écrit dans ses
indicateurs est l'un des deux couples justifiés (``EVIDENCE_PRUDENCE``) :

- ``VERIFIED`` avec ``PARTIALLY_DECLARED`` : historique XM dont chaque valeur d'exécution déclarée a été jugée
  contre une mesure XM ;
- ``NOT_APPLICABLE`` avec ``MEASURED`` : aucune valeur d'exécution déclarée, tous les coûts viennent de mesures XM.

``NOT_APPLICABLE`` avec ``DECLARED`` (données simulées : il n'y avait rien à juger) n'est pas une échappatoire et ne
prouve rien ; une clé absente, nulle, inconnue ou un couple incohérent non plus (échec fermé : le contrat n'impose
pas ces clés). L'enregistrement d'un résultat (``conclusion_refusals``, contrainte de la 0006) ne refuse que la valeur
explicite ``UNVERIFIED`` : un résultat sans prudence justifiée s'enregistre, mais ne sert jamais de preuve. Une
exécution prospective XM, dont les coûts sont observés et rien n'est déclaré, relève du second couple.

**Jour du serveur** : le moteur écrit ``metrics["server_day_measured"]``, vrai ou faux, sur tout résultat complet
(jamais vrai sur une exécution interrompue) ; faux pour tout backtest sur un historique XM sans mesure du jour du
serveur (H-CLK-03), quelles que soient les barres lues ou les positions gardées : l'heure des swaps en dépend aussi.
Seule la valeur ``true`` vaut une mesure : une clé absente, nulle ou d'un autre type n'en est jamais une (une valeur
inconnue n'est jamais favorable). Mêmes refus que ``UNVERIFIED``, et un tel résultat ne sert jamais de preuve.
Limite : seul ce module l'impose ; la base (migrations 0006 et 0010) ne connaît pas cette clé.

**Défaut de données** : le moteur écrit ``metrics["data_quality_resolved"]``, vrai ou faux, sur tout résultat complet
(jamais vrai sur une exécution interrompue) ; faux pour un backtest sur un historique réel dont le rapport de qualité
garde un constat que rien n'explique (``open_defects`` : panne, jour férié, horaire changé, valeur aberrante). Seule la
valeur ``true`` vaut une résolution : une clé absente, nulle ou d'un autre type n'en est jamais une. Un résultat
enregistré avant cette règle, sans la clé, ne conclut donc rien avant un recalcul. Mêmes refus, même limite.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final
from uuid import UUID

from traderia.core.contracts.lab import ExperimentResult, KnowledgeEntry, RegimeState

UNVERIFIED_PRUDENCE: Final = "UNVERIFIED"
EVIDENCE_PRUDENCE: Final = frozenset({("VERIFIED", "PARTIALLY_DECLARED"), ("NOT_APPLICABLE", "MEASURED")})
"""Couples (``execution_prudence``, ``execution_costs``) qui justifient une preuve ; tout autre couple est refusé."""
CONCLUDING_DECISIONS: Final = frozenset({"SUPPORTED", "NOT_SUPPORTED"})
"""Décisions qui concluent (le contrat n'en connaît pas d'autre ; ``INCONCLUSIVE`` ne conclut pas)."""


def is_unverified(result: ExperimentResult) -> bool:
    return result.metrics.get("execution_prudence") == UNVERIFIED_PRUDENCE


def has_evidence_prudence(result: ExperimentResult) -> bool:
    """Vrai seulement si la prudence d'exécution et l'origine des coûts écrites forment un couple justifié, et si
    le résultat ne repose ni sur un jour du serveur XM non mesuré, ni sur un défaut de données ouvert."""
    pair = (result.metrics.get("execution_prudence"), result.metrics.get("execution_costs"))
    # Comparaison sans empreinte : une liste ou un objet écrit à la place d'un texte est un refus, jamais une erreur.
    return any(pair == justified for justified in EVIDENCE_PRUDENCE) and not (
        has_unmeasured_server_day(result) or has_open_data_defect(result)
    )


def has_unmeasured_server_day(result: ExperimentResult) -> bool:
    """Vrai sauf si le résultat porte explicitement ``server_day_measured = true`` : absente, nulle ou d'un autre type,
    la clé compte comme non mesurée."""
    return result.metrics.get("server_day_measured") is not True


def has_open_data_defect(result: ExperimentResult) -> bool:
    """Vrai sauf si le résultat porte explicitement ``data_quality_resolved = true`` : absente, nulle ou d'un autre
    type, la clé compte comme non résolue."""
    return result.metrics.get("data_quality_resolved") is not True


def conclusion_refusals(result: ExperimentResult) -> list[str]:
    """Raisons de refuser l'enregistrement de ``result`` ; vide s'il est recevable."""
    if result.claim != "MARKET" or result.decision not in CONCLUDING_DECISIONS:
        return []
    refusals = []
    if is_unverified(result):
        refusals.append(
            "prudence des coûts d'exécution non vérifiée (aucune mesure XM) : résultat exploratoire, aucune "
            "conclusion MARKET avant un recalcul avec une mesure"
        )
    if has_unmeasured_server_day(result):
        refusals.append(
            "historique XM dont le jour du serveur n'est pas mesuré (H-CLK-03) : résultat exploratoire, aucune "
            "conclusion MARKET avant un recalcul avec une mesure"
        )
    if has_open_data_defect(result):
        refusals.append(
            "défaut de données ouvert dans le rapport de qualité : résultat exploratoire, aucune conclusion MARKET "
            "tant que rien ne l'explique"
        )
    return refusals


def evidence_refusals(cited: Iterable[UUID], results: Iterable[ExperimentResult]) -> list[str]:
    """Chaque expérience citée doit avoir au moins un résultat non invalidé, ``SUPPORTED`` et de prudence justifiée.
    ``results`` : les résultats enregistrés des expériences citées (les autres sont ignorés)."""
    items = list(results)
    invalidated = {r.supersedes_result_id for r in items if r.status == "INVALIDATED"}
    refusals = []
    for experiment_id in dict.fromkeys(cited):
        standing = [
            r
            for r in items
            if r.experiment_id == experiment_id and r.status != "INVALIDATED" and r.result_id not in invalidated
        ]
        if not any(r.decision == "SUPPORTED" and has_evidence_prudence(r) for r in standing):
            refusals.append(f"expérience {experiment_id} : aucun résultat non invalidé SUPPORTED de prudence justifiée")
    return refusals


def knowledge_refusals(entry: KnowledgeEntry, results: Iterable[ExperimentResult]) -> list[str]:
    """Une connaissance ``MARKET`` confirmée repose sur des résultats qui concluent, de prudence justifiée."""
    if entry.status != "SUPPORTED" or entry.claim != "MARKET":
        return []
    return evidence_refusals(entry.evidence_experiment_ids, results)


def regime_refusals(state: RegimeState, results: Iterable[ExperimentResult]) -> list[str]:
    """Un modèle de régime validé repose sur une expérience qui conclut, de prudence justifiée."""
    if state.validation != "VALIDATED" or state.experiment_id is None:
        return []
    return evidence_refusals((state.experiment_id,), results)
