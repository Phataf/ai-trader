"""Chargement et vérification hors ligne du registre des modèles et de la politique de budgets (ADR 0037).

Aucune connexion, aucune lecture de secret : la vérification porte sur la cohérence des fichiers. La présence des
secrets se contrôle à part (``traderia vault check``).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from traderia.config.loading import load_yaml_model
from traderia.core.contracts.models import ALL_ROLES, ModelBudgetPolicy, ModelRegistry

from .pricing import price_unknown


def load_registry(path: Path) -> ModelRegistry:
    return load_yaml_model(path, ModelRegistry)


def load_budget_policy(path: Path) -> ModelBudgetPolicy:
    return load_yaml_model(path, ModelBudgetPolicy)


@dataclass(frozen=True, slots=True)
class Finding:
    level: str  # "refus" : la passerelle refuserait de démarrer ; "avertissement" : à examiner
    message: str


def check(registry: ModelRegistry, policy: ModelBudgetPolicy) -> list[Finding]:
    """Constats sur un registre et une politique déjà valides au regard des contrats."""
    findings: list[Finding] = []
    for entry in registry.entries:
        if entry.status == "RETIRED":
            continue
        if price_unknown(entry):
            findings.append(Finding("refus", f"{entry.model_ref} : modèle distant sans prix déclaré (coût inconnu)"))
        if entry.knowledge_cutoff is None:
            findings.append(
                Finding(
                    "avertissement", f"{entry.model_ref} : date de connaissance inconnue, évaluation historique refusée"
                )
            )
        sensitive = {"ACCOUNT_STATE", "OWNER_CONVERSATION"} & set(entry.allowed_data_classes)
        if entry.sends_data_off_host and sensitive:
            findings.append(
                Finding(
                    "avertissement",
                    f"{entry.model_ref} : {', '.join(sorted(sensitive))} transmis hors du poste "
                    "(décision du propriétaire)",
                )
            )
    for role in ALL_ROLES:
        if registry.active_for(role) is None:
            findings.append(Finding("avertissement", f"rôle {role} : aucun modèle actif, toute requête sera refusée"))
    for role in policy.per_role_daily_usd:
        if registry.active_for(role) is None:
            findings.append(Finding("avertissement", f"plafond du rôle {role} sans modèle actif"))
    return findings
