"""Unités de compte en lecture seule (option O1 de l'étude multicomptes v2) : A, B, C, R, Labo et une ligne réelle.

La liste vient de constantes du code : un changement de liste passe par une PR relue, jamais par un réglage local
(texte du propriétaire du 20/12 : aucun simple changement de compte ne contourne les protections). Ce module ne lit
aucun fichier, ne voit aucun numéro de compte, aucun serveur, aucun montant ni aucun secret : il assemble des noms
logiques, des rôles et des états.

- **Observation** : reprise de la réponse ``/observation`` pour A, seul compte observé aujourd'hui ; « non déployée »
  pour les autres. Une lecture impossible reste « inconnue », jamais « aucune ».
- **Qualification** : Q1 à Q7, tous « non évalués » : aucune source lisible. Elle est affichée, pas appliquée par le
  contrôle.
- **Mandat** : « inconnu » : aucune source lisible par l'API. Jamais « actif ».
- **Ligne réelle** : verrouillée. Le motif du verrou de code suit la constante du noyau, lue à chaque réponse ; les
  autres motifs sont « non évalués ». Aucun motif n'est jamais dit satisfait, et la ligne ne cite aucune procédure.
- **Budget consommé** : aucune source, donc absent ; l'écran affiche « non disponible ».
- R et Labo restent hors de la vue des performances (ADR 0009 et 0031).
"""

from __future__ import annotations

from typing import Final

from traderia.api.schemas import (
    AccountUnitMandateState,
    AccountUnitsResponse,
    AccountUnitView,
    Availability,
    EvaluationState,
    LockMotiveView,
    ObservationFreshness,
    ObservationProof,
    ObservationResponse,
    QualificationCriterion,
    QualificationItemView,
    RealLockMotive,
    RealLockView,
    ResponseMeta,
    UnitObservation,
    UnitRole,
)
from traderia.core import safety

OBSERVED_UNIT: Final = "xm-demo-a"  # seule unité dont la boucle d'observation existe aujourd'hui

# (nom logique, rôle, dans la vue des performances) ; l'ordre est celui de l'écran.
ACCOUNT_UNITS: Final[tuple[tuple[str | None, UnitRole, bool], ...]] = (
    ("xm-demo-a", UnitRole.COMPARISON_A, True),
    ("xm-demo-b", UnitRole.COMPARISON_B, True),
    ("xm-demo-c", UnitRole.COMPARISON_C, True),
    ("xm-demo-r", UnitRole.ACCEPTANCE, False),
    ("xm-demo-lab", UnitRole.RESEARCH, False),
    (None, UnitRole.REAL, False),
)

_QUALIFICATION: Final = tuple(
    QualificationItemView(criterion=criterion, state=EvaluationState.NOT_EVALUATED)
    for criterion in QualificationCriterion
)

_FRESHNESS: Final = {
    ObservationFreshness.FRESH: UnitObservation.OBSERVED,
    ObservationFreshness.LATE: UnitObservation.LATE,
    ObservationFreshness.NO_PROVEN: UnitObservation.NONE,
    ObservationFreshness.NONE: UnitObservation.NONE,
}


def observation_state(observation: ObservationResponse) -> UnitObservation:
    """État d'observation de A, lu dans la réponse ``/observation`` ; rien n'est deviné."""
    if observation.availability is Availability.NOT_DEPLOYED:
        return UnitObservation.NOT_DEPLOYED
    series = observation.series
    if series is not None:
        if series.interrupted:
            return UnitObservation.INTERRUPTED
        return _FRESHNESS[series.freshness]
    if observation.availability is not Availability.AVAILABLE:
        return UnitObservation.UNKNOWN
    if observation.proof is ObservationProof.PROVEN:
        return UnitObservation.OBSERVED
    return UnitObservation.NONE


def real_lock() -> RealLockView:
    """Verrou de la ligne réelle : la constante du noyau est relue à chaque appel, sans copie locale."""
    code_lock = EvaluationState.NOT_EVALUATED if safety.REAL_TRADING_AVAILABLE else EvaluationState.APPLIES
    motives = tuple(
        LockMotiveView(
            motive=motive,
            state=code_lock if motive is RealLockMotive.CODE_LOCK else EvaluationState.NOT_EVALUATED,
        )
        for motive in RealLockMotive
    )
    return RealLockView(motives=motives)


def account_units_response(meta: ResponseMeta, observation: ObservationResponse) -> AccountUnitsResponse:
    a_state = observation_state(observation)
    units = tuple(
        AccountUnitView(
            account_ref=ref,
            role=role,
            in_performance_view=in_view,
            observation=a_state if ref == OBSERVED_UNIT else UnitObservation.NOT_DEPLOYED,
            qualification=_QUALIFICATION,
            mandate_state=AccountUnitMandateState.UNKNOWN,
            real_lock=real_lock() if role is UnitRole.REAL else None,
        )
        for ref, role, in_view in ACCOUNT_UNITS
    )
    return AccountUnitsResponse(meta=meta, units=units)


__all__ = ["ACCOUNT_UNITS", "OBSERVED_UNIT", "account_units_response", "observation_state", "real_lock"]
