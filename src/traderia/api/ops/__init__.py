"""API d'exploitation (jalon 1.9) : ``GET /api/v1/ops/health``, en lecture seule, sur la boucle locale.

États fermés des services (``OpsHealthReport``), absence = ``UNKNOWN``, aucun texte libre. Le chien de garde observe
et notifie ; il ne redémarre rien (le redémarrage relève du gestionnaire de services Windows, chantier 6).
"""

from __future__ import annotations

from .health import (
    DEFAULT_HEARTBEAT_PATH,
    HeartbeatSettings,
    OpsHealth,
    ServiceReader,
    derive_health,
    load_heartbeat_settings,
)

__all__ = [
    "DEFAULT_HEARTBEAT_PATH",
    "HeartbeatSettings",
    "OpsHealth",
    "ServiceReader",
    "derive_health",
    "load_heartbeat_settings",
]
