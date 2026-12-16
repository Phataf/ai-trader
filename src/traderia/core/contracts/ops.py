"""Exploitation : état des services vu par l'API d'exploitation et le chien de garde (jalon 1.9).

Brouillons (``DRAFT_V0``), version 1, jusqu'à la migration de ``tia.service_states`` (instance, dernier changement
d'état). Liste fermée des services, états fermés, absence = ``UNKNOWN``, aucun texte libre.
"""

from __future__ import annotations

from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import Field, model_validator

from .base import ContractModel, UtcDatetime
from .enums import ClockCheck, ServiceState

OpsServiceName = Literal[
    "tia_agent", "tia_control", "tia_exec", "tia_lab", "tia_models", "tia_ops", "tia_sources", "tia_strategy"
]

OPS_SERVICES: Final[tuple[OpsServiceName, ...]] = (
    "tia_agent",
    "tia_control",
    "tia_exec",
    "tia_lab",
    "tia_models",
    "tia_ops",
    "tia_sources",
    "tia_strategy",
)
"""Comptes de service suivis, triés : copie de ``ALL_SERVICE_ROLES`` (``storage.db.roles``) sans ``tia_ui``, qui lit
seulement et n'écrit aucun battement ; c'est le choix déjà fait par ``EXPECTED_SERVICES`` (``api.views``) pour la vue
des services de l'API de lecture. Le noyau n'importe pas ``storage`` ; un test vérifie l'égalité des deux listes,
si bien qu'un rôle ajouté (``tia_watchdog`` à la migration de l'exploitation) rend l'écart visible."""

Seconds = Annotated[int, Field(gt=0, le=86_400)]


class ServiceHealth(ContractModel):
    """État d'un service.

    Pas de ``data_origin`` : ``DataOrigin`` est la provenance de toute donnée de marché, de tout trade et de tout
    résultat ; l'état d'un service n'est rien de cela, c'est une mesure d'exploitation. Aucune valeur nouvelle de
    ``DataOrigin`` n'est donc créée. Le texte libre ``detail`` de ``tia.service_states`` n'est jamais lu.

    ``last_beat_utc`` est absent si et seulement si l'état est ``UNKNOWN`` : un état connu repose sur un battement lu,
    et un état inconnu n'en affiche aucun. ``state_since_utc`` et ``instance_id`` restent absents jusqu'à la migration
    qui les ajoute à ``tia.service_states``.
    """

    service: OpsServiceName
    state: ServiceState
    last_beat_utc: UtcDatetime | None
    state_since_utc: UtcDatetime | None = None
    instance_id: UUID | None = None

    @model_validator(mode="after")
    def _beat_iff_known(self) -> ServiceHealth:
        if (self.last_beat_utc is None) != (self.state is ServiceState.UNKNOWN):
            raise ValueError("battement absent si et seulement si l'état est UNKNOWN")
        return self


class OpsHealthReport(ContractModel):
    """État de tous les services suivis, un par service, dans l'ordre de ``OPS_SERVICES``.

    ``clock_check`` vaut ``UNQUALIFIED`` par défaut : l'âge d'un battement compare l'horloge de l'hôte à un instant
    écrit par la base ; tant que D3 n'a pas qualifié ces horloges, un état dérivé d'un âge n'est pas fiable, et
    l'interface affiche « horloge non qualifiée ». Seul un réglage explicite, après D3, donne ``ACTIVE``.
    """

    generated_at_utc: UtcDatetime
    degraded_after_seconds: Seconds
    stopped_after_seconds: Seconds
    clock_check: ClockCheck = ClockCheck.UNQUALIFIED
    services: tuple[ServiceHealth, ...]

    @model_validator(mode="after")
    def _complete_and_ordered(self) -> OpsHealthReport:
        if self.degraded_after_seconds >= self.stopped_after_seconds:
            raise ValueError("seuils : dégradé avant arrêté")
        if tuple(h.service for h in self.services) != OPS_SERVICES:
            raise ValueError("un état par service suivi, dans l'ordre de OPS_SERVICES")
        return self


__all__ = ["OPS_SERVICES", "OpsHealthReport", "OpsServiceName", "ServiceHealth"]
