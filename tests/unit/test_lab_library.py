"""Bibliothèque de stratégies (jalon 2.5, incrément 1) : versions figées dans une seule famille d'essais, naissance
``DRAFT``, candidature du laboratoire sur preuves de marché confirmées et de prudence justifiée, retrait ; aucun
statut du propriétaire, aucune proposition sur un journal en anomalie. Registre en mémoire (règles de la base :
tests d'intégration)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from tests.contract.test_lab_contracts import REF, T0, TEST, merged, result_data, spec_data, strategy_data
from traderia.core.contracts.enums import ValidationStatus
from traderia.core.contracts.lab import ExperimentResult, ExperimentSpec, StrategySpec, StrategyStatusChange
from traderia.core.ports import FixedClock
from traderia.core.status_journal import StatusAnomaly, VerifiedStatus
from traderia.lab.library import (
    LibraryRefusedError,
    LibraryRegistry,
    StrategyLibrary,
    candidate_refusals,
    load_variant_budgets,
    signal_ids,
)

NOW = T0 + timedelta(days=3)
"""Après l'adoption du budget de variantes (2026-12-08)."""
JUSTIFIED = {
    "execution_prudence": "VERIFIED",
    "execution_costs": "PARTIALLY_DECLARED",
    "server_day_measured": True,
    "data_quality_resolved": True,
}


class MemoryRegistry:
    """Double du registre : versions, journal de statuts (sans lignes du propriétaire), expériences, résultats."""

    def __init__(self) -> None:
        self.versions: list[StrategySpec] = []
        self.changes: list[StrategyStatusChange] = []
        self.specs: dict[UUID, ExperimentSpec] = {}
        self.outcomes: dict[UUID, list[ExperimentResult]] = {}
        self.anomalous: set[tuple[str, str]] = set()

    def register_strategy(self, spec: StrategySpec, birth: StrategyStatusChange) -> None:
        self.versions.append(spec)
        self.changes.append(birth)

    def strategy_versions(self, strategy_id: str) -> list[StrategySpec]:
        return [s for s in self.versions if s.strategy_id == strategy_id]

    def signal_strategies(self, signals: Iterable[str]) -> list[StrategySpec]:
        wanted = set(signals)
        return [s for s in self.versions if wanted & signal_ids(s)]

    def family_strategies(self, family: str) -> list[StrategySpec]:
        return [s for s in self.versions if s.family == family]

    def family_experiments(self, family: str) -> list[ExperimentSpec]:
        return [s for s in self.specs.values() if s.family == family]

    def experiment_specs(self, experiment_ids: Iterable[UUID]) -> dict[UUID, ExperimentSpec]:
        return {i: self.specs[i] for i in experiment_ids if i in self.specs}

    def results(self, experiment_id: UUID) -> list[ExperimentResult]:
        return list(self.outcomes.get(experiment_id, []))

    def propose_status(self, change: StrategyStatusChange, previous_change_id: UUID | None) -> None:
        head = self._journal(change.strategy_id, change.version)[-1].change_id
        assert previous_change_id == head, "proposition sur une tête périmée"
        self.changes.append(change)

    def verified_status(
        self, strategy_id: str, version: str, public_keys: Mapping[str, Ed25519PublicKey]
    ) -> VerifiedStatus:
        journal = self._journal(strategy_id, version)
        last = journal[-1] if journal else None
        anomalies = (
            (StatusAnomaly(change_id=uuid4(), seq=0, reason="signature invalide"),)
            if (strategy_id, version) in self.anomalous
            else ()
        )
        return VerifiedStatus(
            strategy_id=strategy_id,
            version=version,
            status=last.to_status if last else None,
            change_id=last.change_id if last else None,
            anomalies=anomalies,
        )

    def _journal(self, strategy_id: str, version: str) -> list[StrategyStatusChange]:
        return [c for c in self.changes if (c.strategy_id, c.version) == (strategy_id, version)]


def strategy(**changes: Any) -> StrategySpec:
    data = strategy_data(
        strategy_id="trend-breakout", version="1.0.0", family="trend-breakout", parent_version=None, created_at=NOW
    )
    return StrategySpec.model_validate(merged(data, **changes))


def experiment(registry: MemoryRegistry, *, purpose: str = "CONFIRMATORY", **changes: Any) -> ExperimentSpec:
    base: dict[str, Any] = {
        "strategy_id": "trend-breakout",
        "strategy_version": "1.0.0",
        "family": "trend-breakout",
        "purpose": purpose,
        "primary_test": merged(TEST, correction="HOLM" if purpose == "CONFIRMATORY" else "BENJAMINI_HOCHBERG"),
    }
    data = spec_data(**{**base, **changes})
    spec = ExperimentSpec.model_validate(data)
    registry.specs[spec.experiment_id] = spec
    return spec


def supported(registry: MemoryRegistry, spec: ExperimentSpec, metrics: dict[str, Any] | None = None) -> None:
    data = result_data(
        experiment_id=spec.experiment_id, decision="SUPPORTED", metrics={"mean-r": 0.1, **(metrics or JUSTIFIED)}
    )
    registry.outcomes.setdefault(spec.experiment_id, []).append(ExperimentResult.model_validate(data))


@pytest.fixture
def registry() -> MemoryRegistry:
    return MemoryRegistry()


@pytest.fixture
def library(registry: MemoryRegistry) -> StrategyLibrary:
    typed: LibraryRegistry = registry  # le double satisfait le protocole
    return StrategyLibrary(typed, FixedClock(NOW), {}, load_variant_budgets())


# --- date de création -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("offset", "accepted"),
    [
        (timedelta(days=-30), False),  # une date antidatée choisirait un budget plus ancien
        (timedelta(minutes=-5, seconds=-1), False),
        (timedelta(minutes=-5), True),
        (timedelta(0), True),
        (timedelta(minutes=1), True),
        (timedelta(minutes=1, seconds=1), False),
    ],
)
def test_a_version_is_dated_near_its_registration(
    registry: MemoryRegistry, library: StrategyLibrary, offset: timedelta, accepted: bool
) -> None:
    spec = strategy(created_at=NOW + offset)
    if accepted:
        library.register(spec, "version")
    else:
        with pytest.raises(LibraryRefusedError, match="created_at"):
            library.register(spec, "version")
    assert len(registry.versions) == accepted


# --- versions figées ----------------------------------------------------------------------------------------------


def test_a_version_is_born_draft_and_frozen(library: StrategyLibrary, registry: MemoryRegistry) -> None:
    birth = library.register(strategy(), "première version")
    assert (birth.from_status, birth.to_status, birth.decided_by) == (None, ValidationStatus.DRAFT, "LAB_AGENT")
    assert library.status("trend-breakout", "1.0.0").status is ValidationStatus.DRAFT
    with pytest.raises(LibraryRefusedError, match="version est figée"):
        library.register(strategy(), "même version")
    assert len(registry.versions) == 1


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"version": "1.1.0"}, "cite sa version parente"),
        ({"version": "1.1.0", "parent_version": "0.9.0"}, "version parente 0.9.0 inconnue"),
        ({"version": "1.1.0", "parent_version": "1.0.0", "family": "trend-fresh"}, "une seule famille d'essais"),
    ],
)
def test_a_new_version_descends_from_a_registered_one_in_the_same_family(
    library: StrategyLibrary, changes: dict[str, Any], message: str
) -> None:
    library.register(strategy(), "première version")
    with pytest.raises(LibraryRefusedError, match=message):
        library.register(strategy(**changes), "seconde version")
    library.register(strategy(version="1.1.0", parent_version="1.0.0"), "seconde version")


# --- un signal, une famille ------------------------------------------------------------------------------------------


def signal(name: str, role: str = "SIGNAL") -> dict[str, str]:
    return {"role": role, "component_id": name, "component_version": "1.0.0"}


def composed(name: str, *signals: str, family: str, **changes: Any) -> StrategySpec:
    others = (signal("single-entry", "ENTRY"), signal("range-stop", "EXIT"))
    return strategy(
        strategy_id=name,
        family=family,
        components=(*(signal(s) for s in signals), *others),
        parameter_space=(),
        parameters={},
        **changes,
    )


def test_a_limit_variant_cannot_open_its_own_family(library: StrategyLibrary, registry: MemoryRegistry) -> None:
    library.register(composed("trend-breakout", "channel-breakout", family="trend-breakout"), "au marché")
    with pytest.raises(LibraryRefusedError, match=r"signal channel-breakout .*famille trend-breakout"):
        library.register(composed("trend-breakout-limit", "channel-breakout", family="trend-limit"), "limite")
    library.register(composed("trend-breakout-limit", "channel-breakout", family="trend-breakout"), "limite")
    assert library.family_budget("trend-breakout")[1] == {
        ("trend-breakout", "1.0.0"),
        ("trend-breakout-limit", "1.0.0"),
    }


def test_a_new_version_of_a_signal_stays_in_its_family(library: StrategyLibrary) -> None:
    library.register(composed("trend-breakout", "channel-breakout", family="trend-breakout"), "première")
    spec = composed("other", "channel-breakout", family="other")
    newer = spec.components[0].model_copy(update={"component_version": "2.0.0"})
    with pytest.raises(LibraryRefusedError, match="signal channel-breakout"):
        library.register(spec.model_copy(update={"components": (newer, *spec.components[1:])}), "signal 2.0.0")


@pytest.mark.parametrize("family", ["trend-breakout", "mean-reversion", "mixed"])
def test_two_signals_of_different_families_are_always_refused(library: StrategyLibrary, family: str) -> None:
    library.register(composed("trend-breakout", "channel-breakout", family="trend-breakout"), "première")
    library.register(composed("mean-reversion", "deviation-extension", family="mean-reversion"), "deuxième")
    with pytest.raises(LibraryRefusedError, match="plusieurs familles"):
        library.register(composed("mixed", "channel-breakout", "deviation-extension", family=family), "mélange")


def test_a_known_signal_decides_the_family_of_a_new_one(library: StrategyLibrary) -> None:
    library.register(composed("trend-breakout", "channel-breakout", family="trend-breakout"), "première")
    with pytest.raises(LibraryRefusedError, match="signal channel-breakout"):
        library.register(composed("pair", "channel-breakout", "fresh-signal", family="pair"), "neuve")
    library.register(composed("pair", "channel-breakout", "fresh-signal", family="trend-breakout"), "rattachée")
    with pytest.raises(LibraryRefusedError, match="signal fresh-signal"):
        library.register(composed("alone", "fresh-signal", family="alone"), "le signal neuf est désormais connu")


def test_only_signals_bind_a_family(library: StrategyLibrary) -> None:
    """Entrées, filtres et sorties communs ne rapprochent pas deux idées."""
    library.register(composed("trend-breakout", "channel-breakout", family="trend-breakout"), "première")
    library.register(composed("mean-reversion", "deviation-extension", family="mean-reversion"), "deuxième")
    library.register(composed("no-signal", family="no-signal"), "entrée sans signal, admise par le contrat")


def test_a_limit_variant_after_a_confirmation_meets_the_original_cap(
    library: StrategyLibrary, registry: MemoryRegistry
) -> None:
    """La confirmation ferme la famille des expériences, jamais le compte des versions."""
    library.register(composed("trend-breakout", "channel-breakout", family="trend-breakout"), "première")
    for n in range(1, 24):
        version = composed(
            "trend-breakout",
            "channel-breakout",
            family="trend-breakout",
            version=f"1.{n}.0",
            parent_version="1.0.0",
        )
        library.register(version, "variante")
    supported(registry, experiment(registry))  # confirmation de 1.0.0
    with pytest.raises(LibraryRefusedError, match="budget épuisé"):
        library.register(composed("trend-breakout-limit", "channel-breakout", family="trend-breakout"), "limite")
    with pytest.raises(LibraryRefusedError, match="signal channel-breakout"):
        library.register(composed("trend-breakout-limit", "channel-breakout", family="trend-after"), "limite")
    assert len(registry.versions) == 24


# --- candidature --------------------------------------------------------------------------------------------------


def test_a_candidate_rests_on_a_supported_confirmation_of_justified_prudence(
    library: StrategyLibrary, registry: MemoryRegistry
) -> None:
    library.register(strategy(), "première version")
    exploration = experiment(registry, purpose="EXPLORATORY")
    confirmation = experiment(registry)
    supported(registry, exploration)
    supported(registry, confirmation)
    change = library.propose_candidate(
        "trend-breakout", "1.0.0", [exploration.experiment_id, confirmation.experiment_id], "ok"
    )
    assert (change.from_status, change.to_status) == (ValidationStatus.DRAFT, ValidationStatus.LAB_CANDIDATE)
    assert change.evidence_experiment_ids == (exploration.experiment_id, confirmation.experiment_id)
    with pytest.raises(LibraryRefusedError, match="statut LAB_CANDIDATE"):
        library.propose_candidate("trend-breakout", "1.0.0", [confirmation.experiment_id], "encore")


def test_an_exploration_alone_never_makes_a_candidate(library: StrategyLibrary, registry: MemoryRegistry) -> None:
    library.register(strategy(), "première version")
    exploration = experiment(registry, purpose="EXPLORATORY")
    supported(registry, exploration)
    with pytest.raises(LibraryRefusedError, match="aucune confirmation"):
        library.propose_candidate("trend-breakout", "1.0.0", [exploration.experiment_id], "exploration seule")
    assert library.status("trend-breakout", "1.0.0").status is ValidationStatus.DRAFT


@pytest.mark.parametrize(
    ("metrics", "changes", "message"),
    [
        ({"execution_prudence": "NOT_APPLICABLE", "execution_costs": "DECLARED"}, {}, "prudence justifiée"),
        ({}, {"strategy_version": "0.9.0"}, "autre version"),
        ({}, {"strategy_id": "mean-reversion"}, "autre stratégie"),
        ({}, {"claim": "TECHNICAL"}, "affirmations MARKET"),
    ],
)
def test_candidate_evidence_must_be_this_versions_market_evidence(
    library: StrategyLibrary,
    registry: MemoryRegistry,
    metrics: dict[str, Any],
    changes: dict[str, Any],
    message: str,
) -> None:
    library.register(strategy(), "première version")
    confirmation = experiment(registry, **changes)
    supported(registry, confirmation, metrics or None)
    with pytest.raises(LibraryRefusedError, match=message):
        library.propose_candidate("trend-breakout", "1.0.0", [confirmation.experiment_id], "preuve inadmissible")


def test_simulated_or_unknown_evidence_is_refused() -> None:
    spec = strategy()
    simulated = ExperimentSpec.model_validate(
        spec_data(
            strategy_id="trend-breakout",
            strategy_version="1.0.0",
            data_origins=("SIMULATED",),
            datasets=(merged(REF, dataset_id="sim-trend", data_origin="SIMULATED", price_source="sim-trend"),),
        )
    )
    refusals = candidate_refusals(spec, [simulated.experiment_id], {simulated.experiment_id: simulated}, [])
    assert any("SIMULATED" in reason for reason in refusals)
    unknown = uuid4()
    assert any("inconnue du registre" in reason for reason in candidate_refusals(spec, [unknown], {}, []))
    assert candidate_refusals(spec, [], {}, []) == ["une candidature cite ses expériences"]


def test_no_proposal_on_an_anomalous_journal_or_an_unknown_version(
    library: StrategyLibrary, registry: MemoryRegistry
) -> None:
    with pytest.raises(LibraryRefusedError, match="inconnue de la bibliothèque"):
        library.retire("trend-breakout", "1.0.0", "inconnue")
    library.register(strategy(), "première version")
    registry.anomalous.add(("trend-breakout", "1.0.0"))
    with pytest.raises(LibraryRefusedError, match="en anomalie"):
        library.retire("trend-breakout", "1.0.0", "anomalie")


# --- retrait ------------------------------------------------------------------------------------------------------


def test_the_lab_retires_only_what_never_left_it(library: StrategyLibrary, registry: MemoryRegistry) -> None:
    library.register(strategy(), "première version")
    retired = library.retire("trend-breakout", "1.0.0", "abandon")
    assert retired.to_status is ValidationStatus.RETIRED
    with pytest.raises(LibraryRefusedError, match="statut RETIRED"):
        library.retire("trend-breakout", "1.0.0", "encore")
    library.register(strategy(version="1.1.0", parent_version="1.0.0"), "reprise : nouvelle version")
    admitted = StrategyStatusChange(
        change_id=uuid4(),
        strategy_id="trend-breakout",
        version="1.1.0",
        from_status=ValidationStatus.DRAFT,
        to_status=ValidationStatus.DEMO_ADMITTED,
        decided_at=T0,
        decided_by="OWNER",
        reason="acte du propriétaire",
        evidence_experiment_ids=(uuid4(),),
    )
    registry.changes.append(admitted)
    with pytest.raises(LibraryRefusedError, match="statut DEMO_ADMITTED"):
        library.retire("trend-breakout", "1.1.0", "le laboratoire ne retire pas une version admise")
