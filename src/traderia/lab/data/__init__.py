"""Données du laboratoire (jalon 2.1) : catalogue versionné, empreintes, import d'historiques externes, générateurs
simulés déterministes et contrôle qualité.

Chaque jeu de données est un instantané immuable rangé dans ``<racine>/<dataset_id>/<version>/`` : descripteur
(``dataset.json``), rapport de qualité (``quality.json``) et barres en Parquet au format du magasin de marché
(``data/bars/origin=…/account=…/symbol=…/tf=…/date=…/``), lisibles par ``MarketStore`` avec ``as_of``. Les
provenances ne se mélangent jamais : l'import n'écrit que ``EXTERNAL_HISTORICAL`` sous une étiquette ``ext-…``, le
générateur que ``SIMULATED`` sous une étiquette ``sim-…`` ; aucune de ces données n'est une mesure XM. L'instantané du
magasin de la collecte (``snapshot_xm_demo``) prend la provenance du type de la racine : ``XM_DEMO`` pour une racine
opérationnelle, ``SIMULATED`` pour une racine de simulation.
"""

from __future__ import annotations

from .catalog import DatasetCatalog, DatasetQualityError, IntegrityError, LabDataError
from .importer import CsvSource, import_mt5_csv
from .mt5_csv import CsvFormatError, TimeBasis, read_mt5_bars_csv
from .quality import CHECKER_VERSION, DEFAULT_THRESHOLDS, QualityThresholds, check_bars, open_defects
from .recheck import recheck_dataset
from .simulated import GENERATOR_NAME, GENERATOR_VERSION, generate_bars, generate_simulated
from .xm_snapshot import FIRST_SYMBOLS, snapshot_xm_demo

__all__ = [
    "CHECKER_VERSION",
    "DEFAULT_THRESHOLDS",
    "FIRST_SYMBOLS",
    "GENERATOR_NAME",
    "GENERATOR_VERSION",
    "CsvFormatError",
    "CsvSource",
    "DatasetCatalog",
    "DatasetQualityError",
    "IntegrityError",
    "LabDataError",
    "QualityThresholds",
    "TimeBasis",
    "check_bars",
    "generate_bars",
    "generate_simulated",
    "import_mt5_csv",
    "open_defects",
    "read_mt5_bars_csv",
    "recheck_dataset",
    "snapshot_xm_demo",
]
