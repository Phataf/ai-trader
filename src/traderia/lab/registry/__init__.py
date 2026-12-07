"""Registre du laboratoire (jalon 2.2) : préenregistrement, exécutions, expositions de données, résultats de tous les
essais, reproductibilité. La base (schéma ``lab``, migration 0002) en est le garde-fou ; ce paquet en porte les règles
lisibles et testables sans base."""

from __future__ import annotations

from .canonical import spec_digest, unsigned_canonical_json, unsigned_sha256
from .conclusions import (
    CONCLUDING_DECISIONS,
    UNVERIFIED_PRUDENCE,
    conclusion_refusals,
    evidence_refusals,
    knowledge_refusals,
    regime_refusals,
)
from .errors import LabRegistryError
from .exposure import (
    DataExposure,
    DatasetLineage,
    EquivalenceIndex,
    EquivalenceRefusedError,
    ExposureConflict,
    ExposureRefusedError,
    InstrumentEquivalence,
    InstrumentRef,
    check_exposure,
    find_conflicts,
    lineage_closure,
    normalize_symbol_name,
    review_equivalence,
    undeclared_instruments,
    underlying_from_currencies,
)
from .records import ReplayCheck, ResearchRun
from .status import OwnerDecisionRefusedError, StatusAnomaly, VerifiedStatus, verify_status_journal
from .store import PgLabRegistry, RegistryRefusedError

__all__ = [
    "CONCLUDING_DECISIONS",
    "UNVERIFIED_PRUDENCE",
    "DataExposure",
    "DatasetLineage",
    "EquivalenceIndex",
    "EquivalenceRefusedError",
    "ExposureConflict",
    "ExposureRefusedError",
    "InstrumentEquivalence",
    "InstrumentRef",
    "LabRegistryError",
    "OwnerDecisionRefusedError",
    "PgLabRegistry",
    "RegistryRefusedError",
    "ReplayCheck",
    "ResearchRun",
    "StatusAnomaly",
    "VerifiedStatus",
    "check_exposure",
    "conclusion_refusals",
    "evidence_refusals",
    "find_conflicts",
    "knowledge_refusals",
    "lineage_closure",
    "normalize_symbol_name",
    "regime_refusals",
    "review_equivalence",
    "spec_digest",
    "undeclared_instruments",
    "underlying_from_currencies",
    "unsigned_canonical_json",
    "unsigned_sha256",
    "verify_status_journal",
]
