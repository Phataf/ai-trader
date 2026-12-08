"""Démarrage de la collecte : trois barrières avant toute lecture (ADR 0034 § 3 ; exigence du propriétaire du
2026-12-07, relayée par la coordination).

1. Le type de la base PostgreSQL (``check_startup``, migration 0003) correspond à la provenance de la source : source XM
   sur base ``OPERATIONAL``, source ``SIMULATED`` sur base ``SIMULATION``.
2. La racine Parquet de ce type (réglages : racines opérationnelle et de simulation distinctes) porte un marqueur du
   MÊME type que la base.
3. Le magasin s'ouvre avec ce type, le vérificateur de reçus du processus du connecteur et la garde d'espace disque.

Au moindre écart : ``CollectorStartupRefusedError``, aucune lecture.
"""

from __future__ import annotations

from sqlalchemy import Engine

from traderia.core.contracts import DataOrigin
from traderia.core.ports import Clock
from traderia.core.provenance import EnvironmentKind, environment_refusal
from traderia.storage.db.environment import check_startup
from traderia.storage.disk import DiskGuard
from traderia.storage.market import MarketStore, ReceiptVerifier, read_root_kind

from .coverage import CoverageLedger
from .settings import CollectionSettings


class CollectorStartupRefusedError(RuntimeError):
    """Base, racine et source incompatibles : la collecte ne démarre pas."""


def open_collection_store(
    settings: CollectionSettings,
    *,
    database_kind: EnvironmentKind,
    source_origin: DataOrigin,
    clock: Clock,
    receipts: ReceiptVerifier | None,
) -> tuple[MarketStore, CoverageLedger]:
    refusal = environment_refusal(source_origin, database_kind)
    if refusal is not None:
        raise CollectorStartupRefusedError(f"démarrage refusé : {refusal}")
    root = settings.root_for(database_kind)
    marked = read_root_kind(root)
    if marked is not database_kind:
        found = "sans marqueur" if marked is None else marked.value
        raise CollectorStartupRefusedError(f"racine {root} {found} ; base {database_kind.value} : démarrage refusé")
    store = MarketStore(
        root,
        clock,
        kind=database_kind,
        receipts=receipts,
        disk=DiskGuard(root, settings.min_free_bytes),
    )
    return store, CoverageLedger(store, source_origin)


def start_collection(
    engine: Engine,
    settings: CollectionSettings,
    *,
    source_origin: DataOrigin,
    clock: Clock,
    receipts: ReceiptVerifier | None,
) -> tuple[MarketStore, CoverageLedger]:
    """Point d'entrée de l'amorçage : lit le type de la base, puis ouvre la racine du même type."""
    database_kind = check_startup(engine, source_origin)
    return open_collection_store(
        settings, database_kind=database_kind, source_origin=source_origin, clock=clock, receipts=receipts
    )
