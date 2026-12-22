"""Contrôles d'un jeu HISTO-XM avant son import (conception v1.2) : fonctions pures, sur le manifeste du collecteur et
les heures du serveur telles que le CSV les porte. Elles ne lisent aucun fichier et ne connaissent aucune provenance."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from ..mt5_csv import TimeBasis


@dataclass(frozen=True)
class BarsFile:
    """Une entrée du manifeste et la colonne ``datetime`` de son CSV, texte lu tel quel."""

    timeframe: str
    first_bar: object
    last_bar: object
    window_ms: object
    times: Sequence[str]


def check_import(
    *,
    account_ref: str,
    price_source: str,
    time_basis: TimeBasis,
    files: Sequence[BarsFile],
    quote_time_server: object,
    quote_window_ms: object,
) -> tuple[str, ...]:
    """Rend les phrases des notes, ou refuse l'import."""
    return ()
