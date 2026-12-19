"""Règles de la bibliothèque de stratégies (jalon 2.5, incrément 1), lisibles et testables sans base.

- **Version figée** : une version enregistrée ne change jamais ; un changement de règle ou de paramètre est une
  nouvelle version qui cite sa version parente (``parent_version``). Toutes les versions d'une stratégie restent dans
  **une seule famille d'essais** : le nombre d'essais du Sharpe dégonflé, le PBO et les corrections multiples comptent
  toute la descendance, jamais une famille neuve par version.
- **Date de création** : proche de l'heure d'enregistrement, comme le préenregistrement d'une expérience (migration
  0010). Une date antidatée choisirait, pour la famille, un budget de variantes plus ancien.
- **Un signal, une famille** : une stratégie qui emploie le signal d'une stratégie enregistrée porte sa famille. Un
  nouveau nom (version limite d'une stratégie au marché, par exemple) n'ouvre donc pas 24 essais de plus. La règle lit
  les composants, sans rien demander à l'auteur ; la version du composant ne compte pas.
- **Candidature** (``LAB_CANDIDATE``, statut du laboratoire, jamais une qualification) : chaque expérience citée
  porte sur cette stratégie et cette version, affirme sur les marchés (``MARKET``), n'utilise aucune donnée
  ``SIMULATED``, et a un résultat non invalidé ``SUPPORTED`` de prudence justifiée (``evidence_refusals``, règle de la
  2.4). Au moins une citée est une **confirmation** préenregistrée sur segment scellé : une exploration seule ne fait
  pas de candidat. Un résultat historique y reste une conclusion de recherche (ADR 0034 § 4).
- Le laboratoire ne donne que ``DRAFT``, ``LAB_CANDIDATE`` et ``RETIRED``, et seulement à une version qui n'a jamais
  quitté le laboratoire (contrat ``StrategyStatusChange``) ; admission en démo, qualification offensive et
  suspension sont des actes du propriétaire, la qualification passe par la porte statistique du contrôle (ADR 0009).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Final
from uuid import UUID

from traderia.core.contracts import DataOrigin
from traderia.core.contracts.lab import ExperimentResult, ExperimentSpec, StrategySpec
from traderia.lab.registry.conclusions import evidence_refusals

CREATED_BEFORE: Final = timedelta(minutes=5)
CREATED_AFTER: Final = timedelta(minutes=1)


def date_refusals(spec: StrategySpec, now: datetime) -> list[str]:
    if now - CREATED_BEFORE <= spec.created_at <= now + CREATED_AFTER:
        return []
    return [f"created_at {spec.created_at.isoformat()} éloigné de l'heure d'enregistrement {now.isoformat()}"]


def signal_ids(spec: StrategySpec) -> frozenset[str]:
    return frozenset(c.component_id for c in spec.components if c.role == "SIGNAL")


def signal_refusals(spec: StrategySpec, existing: Iterable[StrategySpec]) -> list[str]:
    known = {(signal, s.family) for s in existing for signal in signal_ids(spec) & signal_ids(s)}
    shown = ", ".join(f"{signal} : {family}" for signal, family in sorted(known))
    if len({family for _, family in known}) > 1:
        return [f"signaux de plusieurs familles ({shown}) : composition refusée, aucune famille n'est choisie"]
    return [
        f"signal {signal} déjà employé dans la famille {family} : la stratégie la rejoint, {spec.family} refusée"
        for signal, family in sorted(known)
        if family != spec.family
    ]


def version_refusals(spec: StrategySpec, existing: Iterable[StrategySpec]) -> list[str]:
    """Raisons de refuser l'enregistrement de ``spec`` ; ``existing`` : versions déjà enregistrées (toutes stratégies
    confondues, ou celles de ``spec.strategy_id`` et celles qui partagent un de ses signaux)."""
    existing = list(existing)
    same = [s for s in existing if s.strategy_id == spec.strategy_id]
    versions = {s.version for s in same}
    refusals: list[str] = []
    if spec.version in versions:
        refusals.append(f"{spec.strategy_id} {spec.version} déjà enregistrée : une version est figée")
    if same and spec.parent_version is None:
        refusals.append("une nouvelle version d'une stratégie enregistrée cite sa version parente")
    if spec.parent_version is not None and spec.parent_version not in versions:
        refusals.append(f"version parente {spec.parent_version} inconnue de {spec.strategy_id}")
    families = {s.family for s in same}
    if families and families != {spec.family}:
        refusals.append(
            f"famille {spec.family} différente de celle des versions enregistrées ({', '.join(sorted(families))}) : "
            "toute la descendance compte dans une seule famille d'essais"
        )
    return refusals + signal_refusals(spec, existing)


def candidate_refusals(
    strategy: StrategySpec,
    evidence_experiment_ids: Sequence[UUID],
    cited: Mapping[UUID, ExperimentSpec],
    results: Iterable[ExperimentResult],
) -> list[str]:
    """Raisons de refuser la candidature de ``strategy`` ; ``cited`` : spécifications enregistrées des expériences
    citées, ``results`` : leurs résultats enregistrés."""
    refusals: list[str] = []
    if not evidence_experiment_ids:
        return ["une candidature cite ses expériences"]
    known = [cited[i] for i in dict.fromkeys(evidence_experiment_ids) if i in cited]
    refusals.extend(f"expérience {i} inconnue du registre" for i in evidence_experiment_ids if i not in cited)
    for spec in known:
        where = f"expérience {spec.experiment_id}"
        if (spec.strategy_id, spec.strategy_version) != (strategy.strategy_id, strategy.version):
            refusals.append(f"{where} : porte sur une autre stratégie ou une autre version")
        if spec.claim != "MARKET":
            refusals.append(f"{where} : une candidature repose sur des affirmations MARKET")
        if DataOrigin.SIMULATED in spec.data_origins:
            refusals.append(f"{where} : données SIMULATED, jamais une preuve de marché")
    if known and not any(spec.purpose == "CONFIRMATORY" for spec in known):
        refusals.append("aucune confirmation préenregistrée sur segment scellé parmi les expériences citées")
    refusals.extend(evidence_refusals(evidence_experiment_ids, results))
    return refusals
