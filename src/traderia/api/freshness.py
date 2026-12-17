"""Seuil de fraîcheur de la photographie du compte affichée par l'interface (hypothèse ``H-UI-SNAPSHOT-STALE``).

Au-delà de ce seuil, la dernière photographie reste affichée, marquée « Périmée » ; un montant absent reste
« Inconnu », jamais zéro. La valeur livrée, 300 s, est une hypothèse : la période réelle de capture du connecteur n'est
pas encore mesurée en démo. Elle se règle dans ``config/ui/freshness.yaml`` (sans secret) et figure au registre
``docs/runbook/xm-facts.md``. Fichier absent : valeur livrée ; fichier invalide ou hors bornes : l'API ne démarre pas.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from traderia.config.loading import ConfigError, read_yaml

HYPOTHESIS: Final = "H-UI-SNAPSHOT-STALE"
DEFAULT_FRESHNESS_PATH: Final = Path("config/ui/freshness.yaml")
DEFAULT_SNAPSHOT_STALE_SECONDS: Final = 300
# Bornes : en dessous de 30 s, toute photographie paraîtrait périmée entre deux captures ; au-delà d'une heure, un
# solde ne peut plus être présenté comme actuel.
MIN_SNAPSHOT_STALE_SECONDS: Final = 30
MAX_SNAPSHOT_STALE_SECONDS: Final = 3600
_KEY: Final = "snapshot_stale_after_seconds"


def load_snapshot_stale_seconds(path: Path = DEFAULT_FRESHNESS_PATH) -> int:
    """Seuil en secondes ; ``ConfigError`` si le fichier est illisible, incomplet, inconnu ou hors bornes."""
    if not path.exists():
        return DEFAULT_SNAPSHOT_STALE_SECONDS
    data = read_yaml(path)
    if set(data) != {_KEY}:
        raise ConfigError(f"{path} : un seul champ attendu, {_KEY} ({HYPOTHESIS})")
    value = data[_KEY]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{path} : {_KEY} doit être un nombre entier de secondes ({HYPOTHESIS})")
    if not MIN_SNAPSHOT_STALE_SECONDS <= value <= MAX_SNAPSHOT_STALE_SECONDS:
        raise ConfigError(
            f"{path} : {_KEY} doit être compris entre {MIN_SNAPSHOT_STALE_SECONDS} et "
            f"{MAX_SNAPSHOT_STALE_SECONDS} s ({HYPOTHESIS})"
        )
    return value


__all__ = [
    "DEFAULT_FRESHNESS_PATH",
    "DEFAULT_SNAPSHOT_STALE_SECONDS",
    "HYPOTHESIS",
    "MAX_SNAPSHOT_STALE_SECONDS",
    "MIN_SNAPSHOT_STALE_SECONDS",
    "load_snapshot_stale_seconds",
]
