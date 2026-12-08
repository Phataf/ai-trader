"""Plafonds effectifs des budgets d'IA : politique de budgets bornée par l'autorisation explicite du propriétaire.

Décision de la coordination du 2026-12-07 (DDL des budgets d'IA, point 1) :

- l'autorisation de dépense payante est une **valeur explicite** du propriétaire (``config/models/authorization.yaml``),
  jamais un défaut du code ; seul un changement relu dans une PR fusionnée par le propriétaire la relève ;
- chaque plafond effectif vaut ``min(plafond de la politique, autorisation)`` ; tant que l'autorisation vaut 0, tous
  les plafonds valent 0 et seul un modèle dont le prix déclaré est nul (factice ou local) peut être appelé, car le
  montant réservé est toujours le coût maximal tiré du catalogue des modèles, jamais une valeur de l'appelant ;
- une clé sans plafond est refusée (point 3) ; chaque rôle de ``ModelRole`` reçoit une ligne, le plafond global quand
  la politique n'en fixe pas ; une expérience de trading sans plafond configuré est refusée ;
- l'empreinte des deux fichiers est consignée avec chaque jeu de plafonds écrit en base.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from traderia.config.loading import load_yaml_model
from traderia.core.contracts.base import NonNegativeDecimal, ShortText
from traderia.core.contracts.models import ALL_ROLES, ModelBudgetPolicy

CapKey = str
"""Nom d'une clé de plafond en base : ``global``, ``shadow``, ``role:<ROLE>``, ``experiment:<id>``, ``lab:<uuid>``."""


class ModelSpendAuthorization(BaseModel):
    """Autorisation de dépense d'IA payante, décidée par le propriétaire. Fichier de configuration, pas un contrat
    d'échange : il ne passe pas dans les registres de contrats."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    paid_daily_usd_authorized: NonNegativeDecimal  # 0 tant que le propriétaire n'autorise aucun appel payant
    decided_on: date
    decided_by: Literal["OWNER"]
    note: ShortText = ""
    schema_version: Annotated[int, Field(ge=1, le=1)] = 1


def load_authorization(path: Path) -> ModelSpendAuthorization:
    return load_yaml_model(path, ModelSpendAuthorization)


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def effective_caps(policy: ModelBudgetPolicy, authorization: ModelSpendAuthorization) -> dict[CapKey, Decimal]:
    """Jeu complet des plafonds journaliers : ``global``, ``shadow``, un par rôle, un par expérience configurée."""
    ceiling = authorization.paid_daily_usd_authorized
    roles = {str(role): cap for role, cap in policy.per_role_daily_usd.items()}
    caps: dict[CapKey, Decimal] = {
        "global": min(policy.global_daily_usd, ceiling),
        "shadow": min(policy.shadow_daily_usd, ceiling),
    }
    for role in ALL_ROLES:
        caps[f"role:{role}"] = min(roles.get(role, policy.global_daily_usd), ceiling)
    for experiment_id, cap in sorted(policy.per_experiment_daily_usd.items()):
        caps[f"experiment:{experiment_id}"] = min(cap, ceiling)
    return caps


def cap_key(key: tuple[str, ...]) -> CapKey:
    """Clé du grand livre en mémoire (``("role", r, jour)``) vers la clé de plafond (``role:r``), sans le jour."""
    kind = key[0]
    if kind in {"global", "shadow"}:
        return kind
    if kind in {"role", "experiment", "lab"}:
        return f"{kind}:{key[1]}"
    raise ValueError(f"clé de budget inconnue : {kind}")


def caps_digest(caps: Mapping[CapKey, Decimal]) -> str:
    """Empreinte stable d'un jeu de plafonds, pour les journaux et les tests."""
    text = "\n".join(f"{k}={caps[k].normalize()}" for k in sorted(caps))
    return hashlib.sha256(text.encode()).hexdigest()
