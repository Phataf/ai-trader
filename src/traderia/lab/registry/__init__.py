"""Registre du laboratoire (jalon 2.2) : préenregistrement, exécutions, expositions de données, résultats de tous les
essais, reproductibilité. La base (schéma ``lab``, migration 0002) en est le garde-fou ; ce paquet en porte les règles
lisibles et testables sans base."""

from __future__ import annotations

from .canonical import spec_digest, unsigned_canonical_json, unsigned_sha256
from .conclusions import (
    CONCLUDING_DECISIONS,
    EVIDENCE_PRUDENCE,
    UNVERIFIED_PRUDENCE,
    conclusion_refusals,
    evidence_refusals,
    has_evidence_prudence,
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
    check_session_exposures,
    find_conflicts,
    lineage_closure,
    normalize_symbol_name,
    review_equivalence,
    undeclared_instruments,
    underlying_from_currencies,
)
from .futility import (
    FUTILITY_GRAMMAR_VERSIONS,
    FutilityRule,
    FutilityRuleError,
    check_futility_rule,
    grammar_version_for,
    parse_futility_rule,
)
from .records import ReplayCheck, ResearchRun
from .server_day import (
    UTC_MIDNIGHT,
    DayStart,
    ServerDay,
    ServerDayError,
    registered_server_day,
    result_server_day,
)
from .status import OwnerDecisionRefusedError, StatusAnomaly, VerifiedStatus, verify_status_journal
from .store import FamilyClosedError, PgLabRegistry, RegistryRefusedError

__all__ = [
    "CONCLUDING_DECISIONS",
    "EVIDENCE_PRUDENCE",
    "FUTILITY_GRAMMAR_VERSIONS",
    "UNVERIFIED_PRUDENCE",
    "UTC_MIDNIGHT",
    "DataExposure",
    "DatasetLineage",
    "DayStart",
    "EquivalenceIndex",
    "EquivalenceRefusedError",
    "ExposureConflict",
    "ExposureRefusedError",
    "FamilyClosedError",
    "FutilityRule",
    "FutilityRuleError",
    "InstrumentEquivalence",
    "InstrumentRef",
    "LabRegistryError",
    "OwnerDecisionRefusedError",
    "PgLabRegistry",
    "RegistryRefusedError",
    "ReplayCheck",
    "ResearchRun",
    "ServerDay",
    "ServerDayError",
    "StatusAnomaly",
    "VerifiedStatus",
    "check_exposure",
    "check_futility_rule",
    "check_session_exposures",
    "conclusion_refusals",
    "evidence_refusals",
    "find_conflicts",
    "grammar_version_for",
    "has_evidence_prudence",
    "knowledge_refusals",
    "lineage_closure",
    "normalize_symbol_name",
    "parse_futility_rule",
    "regime_refusals",
    "registered_server_day",
    "result_server_day",
    "review_equivalence",
    "spec_digest",
    "undeclared_instruments",
    "underlying_from_currencies",
    "unsigned_canonical_json",
    "unsigned_sha256",
    "verify_status_journal",
]
