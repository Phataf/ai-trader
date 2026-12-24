"""Ce que l'arrêt d'urgence écrit en base permet de dire.

Une ligne « aucun arrêt » reste la dernière même si le service de contrôle est mort depuis : elle ne se dit que si ce
service bat et se déclare en ordre (``derive_health``, mêmes seuils que l'état des services). Un arrêt actif reste
montré dans tous les cas, ancien sinon. Un doute ne retire donc jamais un arrêt, et retire toujours « aucun arrêt ».
La date de la ligne dit depuis quand ; le dernier battement dit quand ce fut confirmé pour la dernière fois.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Final

from traderia.core.contracts import OpsHealthReport, ServiceState

CONTROL_SERVICE: Final = "tia_control"


@dataclass(frozen=True, slots=True)
class ControlBeat:
    healthy: bool  # le service de contrôle bat à temps et se déclare en ordre
    last_beat: datetime | None


def control_beat(report: OpsHealthReport) -> ControlBeat:
    control = next(service for service in report.services if service.service == CONTROL_SERVICE)
    return ControlBeat(control.state is ServiceState.OK, control.last_beat_utc)


__all__ = ["CONTROL_SERVICE", "ControlBeat", "control_beat"]
