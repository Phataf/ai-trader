"""État des services pour l'API d'exploitation (jalon 1.9) : dérivation pure sur l'horloge injectée.

Règle, service par service de ``OPS_SERVICES`` :

- ligne absente, table illisible, état écrit hors de la liste connue, battement dans le futur au-delà de 60 s :
  ``UNKNOWN``, sans battement affiché ; un battement dans le futur est en plus journalisé en avertissement (horloge
  douteuse), avec le seul nom du service et l'avance en secondes ;
- service qui se déclare arrêté : ``STOPPED`` ;
- âge du battement ≥ ``stopped_after_seconds`` : ``STOPPED`` ; ≥ ``degraded_after_seconds`` : ``DEGRADED`` ;
- sinon, l'état déclaré.

Seules les colonnes ``service``, ``status`` et ``heartbeat_at`` sont utilisées ; le texte libre ``detail`` n'est jamais
lu (``PgReadRepository.services``). Les seuils et la qualification de l'horloge viennent de
``config/ops/heartbeat.yaml`` (sans secret) ; la qualification ne se lit que dans ce fichier et vaut « non qualifiée »
par défaut (D3).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final, Protocol

from traderia.api.read import ServiceRow
from traderia.api.views import attempt
from traderia.config.loading import ConfigError, read_yaml
from traderia.core.contracts.enums import ClockCheck, ServiceState
from traderia.core.contracts.ops import OPS_SERVICES, OpsHealthReport, OpsServiceName, ServiceHealth
from traderia.core.ports import Clock
from traderia.observability.logging import get_logger

DEFAULT_HEARTBEAT_PATH: Final = Path("config/ops/heartbeat.yaml")
DEFAULT_DEGRADED_AFTER_SECONDS: Final = 30
DEFAULT_STOPPED_AFTER_SECONDS: Final = 60
MIN_DEGRADED_AFTER_SECONDS: Final = 10
MAX_STOPPED_AFTER_SECONDS: Final = 3600
FUTURE_TOLERANCE: Final = timedelta(seconds=60)
_KEYS: Final = frozenset({"degraded_after_seconds", "stopped_after_seconds", "clock_check"})

_DECLARED: Final[dict[str, ServiceState]] = {
    **dict.fromkeys(("ok", "running", "up", "ready"), ServiceState.OK),
    "starting": ServiceState.STARTING,
    **dict.fromkeys(("degraded", "warning"), ServiceState.DEGRADED),
    **dict.fromkeys(("stopped", "stopping", "down", "failed"), ServiceState.STOPPED),
}


@dataclass(frozen=True, slots=True)
class HeartbeatSettings:
    degraded_after_seconds: int = DEFAULT_DEGRADED_AFTER_SECONDS
    stopped_after_seconds: int = DEFAULT_STOPPED_AFTER_SECONDS
    clock_check: ClockCheck = ClockCheck.UNQUALIFIED


def _seconds(path: Path, data: dict[str, object], key: str) -> int:
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{path} : {key} doit être un nombre entier de secondes")
    return value


def load_heartbeat_settings(path: Path = DEFAULT_HEARTBEAT_PATH) -> HeartbeatSettings:
    """Réglages ; fichier absent : valeurs livrées (horloge non qualifiée) ; fichier invalide : ``ConfigError``."""
    if not path.exists():
        return HeartbeatSettings()
    data = read_yaml(path)
    if set(data) != _KEYS:
        raise ConfigError(f"{path} : champs attendus {', '.join(sorted(_KEYS))}")
    degraded = _seconds(path, data, "degraded_after_seconds")
    stopped = _seconds(path, data, "stopped_after_seconds")
    if not MIN_DEGRADED_AFTER_SECONDS <= degraded < stopped <= MAX_STOPPED_AFTER_SECONDS:
        raise ConfigError(
            f"{path} : seuils attendus {MIN_DEGRADED_AFTER_SECONDS} s ≤ dégradé < arrêté "
            f"≤ {MAX_STOPPED_AFTER_SECONDS} s"
        )
    raw_check = data["clock_check"]
    if not isinstance(raw_check, str) or raw_check not in {c.value for c in ClockCheck}:
        raise ConfigError(f"{path} : clock_check hors de la liste {', '.join(c.value for c in ClockCheck)}")
    return HeartbeatSettings(degraded, stopped, ClockCheck(raw_check))


def _state(name: OpsServiceName, row: ServiceRow, now: datetime, settings: HeartbeatSettings) -> ServiceHealth:
    declared = _DECLARED.get(row.status.strip().lower(), ServiceState.UNKNOWN)
    beat = row.heartbeat_at.astimezone(UTC)
    ahead = beat - now
    if ahead > FUTURE_TOLERANCE:
        # Horloge douteuse (hôte ou base) : rien n'est démontré. Ni l'instant lu ni aucune autre valeur n'est journalisé.
        get_logger("traderia.api.ops").warning(
            "ops_heartbeat_in_future", service=name, ahead_seconds=int(ahead.total_seconds())
        )
    if declared is ServiceState.UNKNOWN or ahead > FUTURE_TOLERANCE:
        return ServiceHealth(service=name, state=ServiceState.UNKNOWN, last_beat_utc=None)
    age = max(0.0, (now - beat).total_seconds())
    state = declared
    if declared is not ServiceState.STOPPED:
        if age >= settings.stopped_after_seconds:
            state = ServiceState.STOPPED
        elif age >= settings.degraded_after_seconds:
            state = ServiceState.DEGRADED
    return ServiceHealth(service=name, state=state, last_beat_utc=beat)


def derive_health(rows: Sequence[ServiceRow] | None, now: datetime, settings: HeartbeatSettings) -> OpsHealthReport:
    """``rows`` vaut ``None`` si la table n'a pas pu être lue : tout est alors ``UNKNOWN``."""
    by_service = {row.service: row for row in rows or ()}
    services: list[ServiceHealth] = []
    for name in OPS_SERVICES:
        row = by_service.get(name)
        if row is None:
            services.append(ServiceHealth(service=name, state=ServiceState.UNKNOWN, last_beat_utc=None))
        else:
            services.append(_state(name, row, now, settings))
    return OpsHealthReport(
        generated_at_utc=now,
        degraded_after_seconds=settings.degraded_after_seconds,
        stopped_after_seconds=settings.stopped_after_seconds,
        clock_check=settings.clock_check,
        services=tuple(services),
    )


class ServiceReader(Protocol):
    def services(self) -> Sequence[ServiceRow]: ...


class OpsHealth:
    """Lecture de ``tia.service_states`` par le dépôt en lecture seule, puis dérivation sur l'horloge injectée."""

    def __init__(self, repo: ServiceReader, clock: Clock, settings: HeartbeatSettings) -> None:
        self._repo = repo
        self._clock = clock
        self._settings = settings

    def health(self) -> OpsHealthReport:
        result = attempt("ops_health", self._repo.services)
        return derive_health(result.value, self._clock.now(), self._settings)
