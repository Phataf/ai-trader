"""Importeur commun des historiques (lot 2, chantier 3, relu par le chantier 2) : gabarits déclaratifs des sources
externes, conventions horaires, fusion Bid et Ask en barres Bid avec spread en points, retrait borné des barres de
remplissage des fermetures, et chemin des fichiers du collecteur HISTO-XM.

Aucun fichier existant de ``lab/data`` n'est modifié : ce sous-paquet réutilise le catalogue, la lecture CSV MT5 et le
contrôle qualité. Aucune donnée externe n'est une mesure XM ; aucune donnée réelle n'est importée avant la décision
SOURCE-HISTO du propriétaire.
"""

from __future__ import annotations

from .h1 import H1_RULE_VERSION, H1Result, prove
from .histo_xm import MANIFEST_NAME, import_histo_xm
from .importer import ExternalSource, check_rights, import_external_bars
from .layouts import (
    CsvLayout,
    SideRow,
    SideSeries,
    bid_ask_candles_layout,
    compact_semicolon_layout,
    read_layout_csv,
)
from .normalize import FlatRemoval, Normalized, bid_only, drop_flat_closed_bars, merge_bid_ask, removable_flat_runs
from .time_convention import TimeConvention

__all__ = [
    "H1_RULE_VERSION",
    "MANIFEST_NAME",
    "CsvLayout",
    "ExternalSource",
    "FlatRemoval",
    "H1Result",
    "Normalized",
    "SideRow",
    "SideSeries",
    "TimeConvention",
    "bid_ask_candles_layout",
    "bid_only",
    "check_rights",
    "compact_semicolon_layout",
    "drop_flat_closed_bars",
    "import_external_bars",
    "import_histo_xm",
    "merge_bid_ask",
    "prove",
    "read_layout_csv",
    "removable_flat_runs",
]
