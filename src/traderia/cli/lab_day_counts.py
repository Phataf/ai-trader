"""Phrases des comptes de jours, pour la sortie du contrôle à blanc et de l'import. Affichage seul : les comptes
viennent de ``traderia.lab.backtest.day_counts``."""

from __future__ import annotations

from traderia.lab.backtest.day_counts import DayCounts
from traderia.lab.registry.gate2_record import GATE2_EXPOSED_FROM, GATE2_MIN_DEPTH_TRADING_DAYS


def report_lines(counts: DayCounts) -> tuple[str, ...]:
    """Les comptes en phrases ; chacune dit sur quelle heure elle compte."""
    limit = f"{GATE2_EXPOSED_FROM:%Y-%m-%d}"
    gate = (
        f"Porte 2 (avant le {limit}, en UTC selon la convention horaire déclarée) : {counts.gate_days} jours de "
        f"trading, du lundi au vendredi ; {GATE2_MIN_DEPTH_TRADING_DAYS} exigés."
    )
    clock = (
        "Journées du serveur : date de l'horloge du serveur telle qu'écrite dans l'export, début à 0 h supposé, non "
        "mesuré."
    )
    server = f"Du lundi au vendredi, avant le {limit}"
    if not counts.server_days:
        return gate, clock, f"{server} : aucune journée."
    return (
        gate,
        clock,
        f"{server} : {counts.server_days} journées avec au moins une barre, {counts.empty_server_days} sans aucune.",
        f"Journée pleine : {counts.full_day_bars} barres, le nombre le plus fréquent ({counts.full_days} journées).",
        f"Il manque plus de 1 h à {counts.missing_over_1h} journées, plus de 4 h à {counts.missing_over_4h}, plus de "
        f"7 h 30 à {counts.missing_over_7h30}.",
    )


__all__ = ["report_lines"]
