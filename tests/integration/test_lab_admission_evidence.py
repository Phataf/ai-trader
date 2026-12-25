"""Preuves d'une admission jugées par la base (migration 0021, ADR 0036, amendement 1), sur des bases jetables.

Chaque cas est présenté deux fois : au registre Python, puis à la base seule, par une écriture directe correctement
signée. Les deux rendent le même verdict, celui qu'attend le cas. Les données sont fictives."""

from __future__ import annotations

import hashlib
import importlib
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from tests.contract.test_lab_contracts import (
    REPRO,
    SPLIT,
    TEST,
    dataset,
    merged,
    result_data,
    simulated_dataset,
    spec_data,
    strategy_data,
)
from tests.integration.admission_support import SEALED_LONG_ENOUGH
from tests.integration.test_lab_registry_rules import Lab, engine_metrics, equivalence, raw, ref_of
from tests.pg_support import PgTestDatabase
from tests.unit.test_lab_admission import GATE2, JUSTIFIED, SCENARIOS
from tests.unit.test_lab_gate2_record import REGION, VALUES
from traderia.core.contracts import SignedEnvelope, StrategyStatusDecision, ValidationStatus
from traderia.core.contracts.lab import ExperimentResult, ExperimentSpec, StrategySpec, StrategyStatusChange
from traderia.core.provenance import EnvironmentKind
from traderia.core.signing import seal
from traderia.core.status_journal import JournalRow, verify_status_journal
from traderia.lab.registry import DataExposure, OwnerDecisionRefusedError, PgLabRegistry, unsigned_sha256
from traderia.lab.registry.gate2_record import rounded_money
from traderia.lab.registry.store import insert_row
from traderia.storage.db import migrate
from traderia.storage.db import roles as r

pytestmark = pytest.mark.integration

S = ValidationStatus
KEY = Ed25519PrivateKey.generate()  # clé d'essai, créée à chaque session
KEYS = {"owner-2026": KEY.public_key()}
MIGRATION = importlib.import_module("traderia.storage.db.migrations.versions.0021_admission_evidence")
BEFORE: str = MIGRATION.down_revision
T0 = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2)
DECLARED = "DECLARED_NOT_MEASURED"


class Base:
    """Registre peuplé : une exploration qui tient la porte 2, une confirmation qui conclut, une candidature."""

    def __init__(self, db: PgTestDatabase) -> None:
        self.db = db
        self.ops = db.as_role("tia_ops")
        self.lab = Lab(PgLabRegistry(db.as_role("tia_lab")))
        self.registry = self.lab.registry
        self.strategy = StrategySpec.model_validate(strategy_data(version="1.0.0", parent_version=None))
        self.registry.add_strategy(self.strategy)
        self.specs: dict[UUID, ExperimentSpec] = {}
        self.head: StrategyStatusChange | None = None
        self.explored = self.experiment()
        self.execution = self.result(self.explored, GATE2)
        self.confirmed = self.experiment("CONFIRMATORY")
        self.conclusion = self.result(self.confirmed, JUSTIFIED, decision="SUPPORTED")
        self.propose(S.DRAFT)
        self.propose(S.LAB_CANDIDATE, self.confirmed)

    # --- recherche --------------------------------------------------------------------------------------------------

    def experiment(self, purpose: str = "EXPLORATORY", **over: Any) -> UUID:
        correction = "HOLM" if purpose == "CONFIRMATORY" else "BENJAMINI_HOCHBERG"
        split = SEALED_LONG_ENOUGH if purpose == "CONFIRMATORY" else SPLIT
        spec = self.lab.experiment(
            purpose=purpose, primary_test=merged(TEST, correction=correction), split=split, **over
        )
        self.specs[spec.experiment_id] = spec
        return spec.experiment_id

    def simulated(self) -> UUID:
        data = simulated_dataset(dataset_id="sim-gbm-bars")  # le jeu externe du registre porte déjà le nom par défaut
        self.registry.add_dataset(data)
        self.registry.declare_equivalence(equivalence(data.price_source, "XAUUSD", "metal:XAU/USD"))
        return self.experiment(datasets=(ref_of(data),), data_origins=("SIMULATED",))

    def build(self, experiment: UUID, metrics: Mapping[str, Any], **over: Any) -> ExperimentResult:
        spec = self.specs[experiment]
        status = over.get("status", "COMPLETED")
        data = {
            "experiment_id": experiment,
            "claim": spec.claim,
            "completed_at": datetime.now(UTC) + timedelta(hours=2),
            "reproducibility": {**REPRO, "spec_sha256": spec.spec_sha256},
            "decision": "INCONCLUSIVE",
            "n_observations": 150,
            "data_origins": ("EXTERNAL_HISTORICAL",),
            "cost_scenarios": SCENARIOS,
            "metrics": {**engine_metrics(spec, status), **metrics},
        }
        return ExperimentResult.model_validate(result_data(**{**data, **over}))

    def result(
        self,
        experiment: UUID,
        metrics: Mapping[str, Any],
        *,
        exposed: tuple[tuple[str, str], ...] = tuple(REGION),
        **over: Any,
    ) -> ExperimentResult:
        spec = self.specs[experiment]
        run = self.lab.run(spec, at=datetime.now(UTC))
        for start, end in exposed:
            origins = ("SIMULATED",) if "SIMULATED" in spec.data_origins else ("EXTERNAL_HISTORICAL",)
            exposure = self.lab.exposure(spec, run, role="EXPLORATION", start=start, end=end, data_origins=origins)
            if origins == ("SIMULATED",):
                keys = [f"{item.dataset_id}@{item.version}" for item in spec.datasets]
                datasets, instruments = self.registry.closure(keys)
                exposure = DataExposure.model_validate(
                    {**exposure.model_dump(), "datasets": datasets, "instruments": instruments}
                )
            self.registry.record_exposure(exposure)
        item = self.build(experiment, metrics, **over)
        self.registry.record_result(item, run.run_id)
        return item

    def decide(self, base: UUID | str, experiment: UUID) -> ExperimentResult:
        """Résultat de décision statistique ; il a sa propre exécution, sans exposition."""
        metrics = {**GATE2, "decides_result_id": str(base)}
        return self.result(experiment, metrics, exposed=(), decision="SUPPORTED")

    def invalidate(self, item: ExperimentResult) -> ExperimentResult:
        withdrawn = self.build(
            item.experiment_id, {}, status="INVALIDATED", supersedes_result_id=item.result_id, cost_scenarios=()
        )
        self.registry.record_result(withdrawn, None)
        return withdrawn

    # --- journal ----------------------------------------------------------------------------------------------------

    def change(self, target: ValidationStatus, *cited: UUID, by: str = "OWNER", reason: str) -> StrategyStatusChange:
        return StrategyStatusChange(
            change_id=uuid4(),
            strategy_id=self.strategy.strategy_id,
            version=self.strategy.version,
            from_status=self.head.to_status if self.head else None,
            to_status=target,
            decided_at=datetime.now(UTC),
            decided_by=by,
            reason=reason,
            evidence_experiment_ids=cited,
            certificate_ref="a" * 64 if target is S.OFFENSIVE_QUALIFIED else None,
        )

    def propose(self, target: ValidationStatus, *cited: UUID) -> None:
        item = self.change(target, *cited, by="LAB_AGENT", reason="proposition")
        self.registry.propose_status(item, self.head.change_id if self.head else None)
        self.head = item

    def sign(self, target: ValidationStatus, *cited: UUID, reason: str) -> SignedEnvelope:
        assert self.head is not None
        now = datetime.now(UTC)
        decision = StrategyStatusDecision(
            decision_id=uuid4(),
            issued_at=now - timedelta(hours=1),
            valid_from=now - timedelta(hours=1),
            valid_until=now + timedelta(hours=1),
            strategy_id=self.strategy.strategy_id,
            version=self.strategy.version,
            strategy_spec_sha256=unsigned_sha256(self.strategy),
            previous_change_id=self.head.change_id,
            from_status=self.head.to_status,
            to_status=target,
            reason=reason,
            evidence_experiment_ids=cited,
            certificate_ref="a" * 64 if target is S.OFFENSIVE_QUALIFIED else None,
        )
        return seal(decision, KEY, "owner-2026", now)

    def through_python(self, target: ValidationStatus, *cited: UUID, reason: str = "motif") -> str | None:
        """Motifs du registre, sans écrire : le chemin vérifié, arrêté juste avant l'écriture."""
        envelope = self.sign(target, *cited, reason=reason)
        registry = ReadOnly(self.ops)
        try:
            registry.record_owner_status(envelope, KEYS, datetime.now(UTC))
        except OwnerDecisionRefusedError as refused:
            return str(refused)
        return None

    def directly(self, target: ValidationStatus, *cited: UUID, reason: str = "motif") -> str | None:
        """Écriture directe de la décision signée ; motif de la base, ou ``None`` si elle l'accepte."""
        assert self.head is not None
        item = self.change(target, *cited, reason=reason)
        envelope = self.sign(target, *cited, reason=reason)
        stored = envelope.model_dump_json()
        extra = {
            "previous_change_id": self.head.change_id,
            "owner_decision_id": envelope.payload["decision_id"],
            "owner_envelope": stored,
            "owner_envelope_sha256": hashlib.sha256(stored.encode()).hexdigest(),
        }
        try:
            with self.ops.begin() as connection:
                insert_row(connection, "strategy_status_changes", item, extra)
                for experiment in cited:
                    connection.execute(
                        text("INSERT INTO lab.strategy_status_evidence VALUES (:c, :e)"),
                        {"c": item.change_id, "e": experiment},
                    )
        except DBAPIError as error:
            return str(error.orig)
        self.head = item
        return None

    def both(self, target: ValidationStatus, *cited: UUID, reason: str = "motif") -> str | None:
        """Même verdict des deux côtés ; en cas de refus, la base n'a rien écrit."""
        before = self.registry.status_head(self.strategy.strategy_id, self.strategy.version)
        python = self.through_python(target, *cited, reason=reason)
        database = self.directly(target, *cited, reason=reason)
        assert (python is None) == (database is None), (python, database)
        if database is not None:
            assert "preuves refusées" in database
            assert self.registry.status_head(self.strategy.strategy_id, self.strategy.version) == before
            return database
        return None

    def blocked(self) -> tuple[str, ...]:
        """Blocage lu par le registre ; la base rend le même verdict."""
        assert self.head is not None
        status = self.registry.verified_status(self.strategy.strategy_id, self.strategy.version, KEYS)
        assert not status.degraded and status.status is self.head.to_status
        with self.ops.connect() as connection:
            found = connection.execute(text("SELECT lab.entry_block(:c)"), {"c": self.head.change_id}).scalar_one()
        assert (found == "") == (status.entry_block == ()), (found, status.entry_block)
        return status.entry_block

    def shown_block(self) -> str:
        """Motif rendu par la base, le seul que lit le service de contrôle ; le verdict Python est comparé avant."""
        assert self.head is not None
        assert self.blocked() != ()
        with self.ops.connect() as connection:
            found = connection.execute(text("SELECT lab.entry_block(:c)"), {"c": self.head.change_id}).scalar_one()
        return str(found)

    def admit(self) -> None:
        assert self.both(S.DEMO_ADMITTED, self.explored, self.confirmed) is None
        assert self.blocked() == ()


class ReadOnly(PgLabRegistry):
    """Tout le chemin vérifié, sauf l'écriture."""

    def _status(self, change: StrategyStatusChange, previous: UUID | None, owner: Mapping[str, Any] | None) -> None:
        return None


@pytest.fixture
def base(pg_db: PgTestDatabase) -> Iterator[Base]:
    with pg_db.child() as child:
        yield Base(child)


# --- parcours recevable ---------------------------------------------------------------------------------------------


def test_the_complete_path_is_accepted_and_read_without_a_block(base: Base) -> None:
    base.admit()
    assert base.both(S.OFFENSIVE_QUALIFIED, base.explored, base.confirmed) is None
    assert base.blocked() == ()


# --- cas refusés, un par un -----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Case:
    """Une expérience de plus, dans un seul cas ; ``shown`` : morceau du motif de la base, ``None`` si recevable."""

    prepare: Callable[[Base, UUID], object]
    shown: str | None
    spec: Mapping[str, Any] | None = None


def recorded(metrics: Mapping[str, Any], **over: Any) -> Callable[[Base, UUID], object]:
    return lambda base, extra: base.result(extra, metrics, **over)


def then(*steps: Callable[[Base, UUID], object]) -> Callable[[Base, UUID], object]:
    return lambda base, extra: [step(base, extra) for step in steps]


def fallen(base: Base, extra: UUID) -> object:
    return base.invalidate(base.result(extra, JUSTIFIED))


def without(key: str) -> dict[str, Any]:
    return {name: value for name, value in JUSTIFIED.items() if name != key}


UNJUSTIFIED = "coûts ou données non justifiés"
CASES: dict[str, Case] = {
    "recevable": Case(recorded(JUSTIFIED), None),
    "second couple justifié": Case(
        recorded({**JUSTIFIED, "execution_prudence": "NOT_APPLICABLE", "execution_costs": "MEASURED"}), None
    ),
    "simulée, résultat seul": Case(
        recorded(JUSTIFIED, data_origins=("EXTERNAL_HISTORICAL", "SIMULATED")), "données simulées"
    ),
    "coûts déclarés": Case(recorded({**JUSTIFIED, "costs_basis": DECLARED}), "coûts déclarés"),
    "coûts déclarés, valeur nulle": Case(recorded({**JUSTIFIED, "costs_basis": None}), "coûts déclarés"),
    "coûts déclarés, exécution interrompue": Case(
        then(recorded(JUSTIFIED), recorded({"costs_basis": DECLARED}, status="ABORTED")), "coûts déclarés"
    ),
    "interrompue sans coûts, à côté d'une bonne": Case(then(recorded(JUSTIFIED), recorded({}, status="ABORTED")), None),
    "aucun résultat": Case(lambda base, extra: None, "aucun résultat"),
    "résultat interrompu seul": Case(recorded({}, status="ABORTED"), "aucun résultat"),
    "résultat FUTILE seul": Case(recorded(JUSTIFIED, status="FUTILE"), "aucun résultat"),
    "autre version": Case(recorded(JUSTIFIED), "autre stratégie", {"strategy_version": "1.0.1"}),
    "autre stratégie": Case(recorded(JUSTIFIED), "autre stratégie", {"strategy_id": "autre-strategie"}),
    **{f"{key} absente": Case(recorded(without(key)), UNJUSTIFIED) for key in JUSTIFIED},
    **{
        f"{key} = {value!r}": Case(recorded({**JUSTIFIED, key: value}), UNJUSTIFIED)
        for key in JUSTIFIED
        for value in (None, "INCONNU", 1, "true", ["VERIFIED"], {"a": "VERIFIED"})
    },
}


@pytest.mark.parametrize("name", list(CASES))
def test_one_cited_experiment_is_enough_to_refuse(base: Base, name: str) -> None:
    case = CASES[name]
    extra = base.experiment(**(case.spec or {}))
    case.prepare(base, extra)
    refused = base.both(S.DEMO_ADMITTED, base.explored, base.confirmed, extra)
    if case.shown is None:
        assert refused is None
    else:
        assert refused is not None and case.shown in refused and str(extra) in refused


def test_a_simulated_experiment_is_refused(base: Base) -> None:
    extra = base.simulated()
    refused = base.both(S.DEMO_ADMITTED, base.explored, base.confirmed, extra)
    assert refused is not None and "données simulées" in refused


def test_a_decision_without_a_sound_base_counts_only_to_refuse(base: Base) -> None:
    for target in (uuid4(), "elle-même", base.execution.result_id):  # introuvable, mal formée, autre expérience
        extra = base.experiment()
        base.decide(target, extra)
        refused = base.both(S.DEMO_ADMITTED, base.explored, base.confirmed, extra)
        assert refused is not None and "aucun résultat" in refused


def test_a_decision_falls_with_the_run_it_judges(base: Base) -> None:
    extra = base.experiment()
    run = base.result(extra, JUSTIFIED)
    first = base.decide(run.result_id, extra)
    base.decide(first.result_id, extra)  # une décision qui en juge une autre ne la remplace pas
    base.invalidate(run)
    refused = base.both(S.DEMO_ADMITTED, base.explored, base.confirmed, extra)
    assert refused is not None and "aucun résultat" in refused


# --- porte 2 --------------------------------------------------------------------------------------------------------


def gate(net: str = "30", stress: str = "10.5", multiplier: str = "1.5", trades: int = 150, **over: Any) -> Any:
    """Mesure et scénarios cohérents entre eux ; ``over`` remplace des champs de la seule mesure."""
    thirds = over.pop("thirds", None) or ["10", "10", str(Decimal(net) - 20)]
    values = {
        **VALUES,
        "n_trades": trades,
        "net_realistic": net,
        "net_spread_stress": stress,
        "spread_multiplier": multiplier,
        "subperiod_net": thirds,
        **over,
    }
    scenarios = (
        {**SCENARIOS[0], "metrics": {"net_pnl": rounded_money(Decimal(net))}, "n_observations": trades},
        {
            **SCENARIOS[1],
            "metrics": {"net_pnl": rounded_money(Decimal(stress))},
            "spread_multiplier": multiplier,
            "n_observations": trades,
        },
    )
    return {
        "metrics": {**JUSTIFIED, "gate2": {k: v for k, v in values.items() if v is not ...}},
        "cost_scenarios": scenarios,
        "n_observations": trades,
    }


LATE = (("2022-01-03T00:00:00Z", "2025-01-02T00:00:00Z"),)
SHORT = (("2023-01-05T00:00:00Z", "2025-01-01T00:00:00Z"),)  # 519 jours du lundi au vendredi
GATES: dict[str, tuple[dict[str, Any], bool]] = {
    "nominal": (gate(), True),
    "gain nul": (gate("0", thirds=["10", "10", "-20"]), False),
    "gain minuscule": (gate("0.00000001", thirds=["1", "1", "-1.99999999"]), True),
    "gain négatif que l'arrondi cache": (gate("-0.000000001", thirds=["1", "1", "-2.000000001"]), False),
    "stress nul": (gate(stress="0"), False),
    "un seul tiers positif": (gate(thirds=["40", "-5", "-5"]), False),
    "tiers nul": (gate(thirds=["30", "0", "0"]), False),
    "149 trades": (gate(trades=149), False),
    "519 jours": (gate(trading_days=519), False),
    "520 jours": (gate(trading_days=520), True),
    "plus de jours que la région": (gate(trading_days=9999), False),
    "somme différente": (gate(thirds=["10", "10", "11"]), False),
    "demie vers le pair, haut": (gate("0.000000015", thirds=["1", "1", "-1.999999985"]), True),
    "demie vers le pair, bas": (gate("20.000000025", thirds=["10", "10", "0.000000025"]), True),
    "clé en trop": (gate(verdict=True), False),
    "clé en moins": (gate(trading_days=...), False),
    "autre version des critères": (gate(criteria_version="1.0.1"), False),
    "nombre en texte": (gate(trading_days="780"), False),
    "booléen": (gate(trading_days=True), False),
    "gain en nombre": (gate(net_realistic=30), False),
    "gain à exposant": (gate(net_realistic="3E+1"), False),
    "gain NaN": (gate(net_realistic="NaN"), False),
    "gain différent du scénario": (gate(net_realistic="31", thirds=["10", "10", "11"]), False),
    "tiers en objet": (gate(subperiod_net={"a": 1}), False),
    "deux tiers": (gate(subperiod_net=["15", "15"]), False),
    "région en texte": (gate(region="2022"), False),
    "région sans fuseau": (gate(region=["2022-01-03T00:00:00", "2025-01-01T00:00:00"]), False),
    "autre période exposée": ({**gate(), "exposed": SHORT}, False),
    "deux périodes exposées": ({**gate(), "exposed": (*REGION, *SHORT)}, False),
    "aucune exposition": ({**gate(), "exposed": ()}, False),
    "finie après la période déjà vue": ({**gate(region=list(LATE[0])), "exposed": LATE}, False),
}


@pytest.mark.parametrize("name", list(GATES))
def test_gate_two_gives_the_same_verdict_on_both_sides(base: Base, name: str) -> None:
    given, met = GATES[name]
    data = dict(given)
    extra = base.experiment()
    base.result(extra, data.pop("metrics"), **data)
    refused = base.both(S.DEMO_ADMITTED, extra, base.confirmed)
    assert (refused is None) is met, refused
    if refused is not None:
        assert "porte 2 non satisfaite" in refused


def test_a_missing_measure_and_a_second_failing_run_refuse(base: Base) -> None:
    refused = base.both(S.DEMO_ADMITTED, base.confirmed)
    assert refused is not None and "porte 2 non satisfaite" in refused
    base.result(base.explored, JUSTIFIED)
    refused = base.both(S.DEMO_ADMITTED, base.explored, base.confirmed)
    assert refused is not None and "porte 2 non satisfaite" in refused


@pytest.mark.parametrize(
    "value",
    ["0", "0.000000005", "0.000000015", "0.000000025", "-0.000000005", "-0.000000015", "-0.000000025",
     "0.0000000050000001", "-0.0000000149999", "123456789012345.123456785", "999999999999999.999999995"],
)  # fmt: skip
def test_the_rounding_of_the_database_is_the_one_of_the_journal(base: Base, value: str) -> None:
    with base.ops.connect() as connection:
        found = connection.execute(text("SELECT lab.half_even(CAST(:v AS numeric))"), {"v": value}).scalar_one()
    assert found == Decimal(rounded_money(Decimal(value)))


@pytest.mark.parametrize("zone", ["UTC", "America/New_York", "Asia/Tokyo"])
def test_the_session_time_zone_changes_nothing(base: Base, zone: str) -> None:
    with base.ops.begin() as connection:
        connection.execute(text("SELECT set_config('TimeZone', :z, true)"), {"z": zone})
        met = connection.execute(text("SELECT lab.run_meets_gate2(:r)"), {"r": base.execution.result_id}).scalar_one()
        days = connection.execute(
            text("SELECT lab.weekdays('2022-01-03T00:00:00Z', '2022-01-10T00:00:00Z'),"
                 " lab.weekdays('2022-01-03T00:00:01Z', '2022-01-09T23:59:59Z'),"
                 " lab.region_text('2022-01-03T00:00:00.120000Z')")
        ).one()  # fmt: skip
    assert met is True and tuple(days) == (5, 4, "2022-01-03T00:00:00.120000Z")


# --- candidature ----------------------------------------------------------------------------------------------------


def test_no_admission_without_a_candidacy_even_through_a_suspension(pg_db: PgTestDatabase) -> None:
    for detour in (False, True):
        with pg_db.child() as child:
            base = Base(child)
            base.propose(S.DRAFT)  # candidature retirée
            if detour:
                assert base.both(S.SUSPENDED) is None
            refused = base.both(S.DEMO_ADMITTED, base.explored, base.confirmed)
            assert refused is not None and "candidature" in refused
            if detour:
                assert base.both(S.LAB_CANDIDATE, base.confirmed) is None
            else:
                base.propose(S.LAB_CANDIDATE, base.confirmed)
            base.admit()


def test_a_candidacy_without_a_confirmation_or_a_conclusion_is_refused(base: Base) -> None:
    base.propose(S.DRAFT)
    base.propose(S.LAB_CANDIDATE, base.explored)
    refused = base.both(S.DEMO_ADMITTED, base.explored, base.confirmed)
    assert refused is not None and "candidature" in refused


def test_the_signed_reason_states_the_exact_count(base: Base) -> None:
    base.invalidate(base.execution)
    base.result(base.explored, GATE2)
    cited = (base.explored, base.confirmed)
    for reason in ("motif", "motif\nrésultats invalidés : 0", "motif\nrésultats invalidés : 11",
                   "motif, résultats invalidés : 1", "résultats invalidés : 1\nrésultats invalidés : 2"):  # fmt: skip
        refused = base.both(S.DEMO_ADMITTED, *cited, reason=reason)
        assert refused is not None and "résultats invalidés : 1" in refused, reason
    assert base.both(S.DEMO_ADMITTED, *cited, reason="motif\nrésultats invalidés : 1") is None


# --- après l'admission ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("proof", ["admission", "candidature"])
def test_an_invalidated_proof_blocks_until_a_new_signed_admission(base: Base, proof: str) -> None:
    base.admit()
    fallen_proof = base.execution if proof == "admission" else base.conclusion
    base.invalidate(fallen_proof)
    experiment = fallen_proof.experiment_id
    metrics, decision = (GATE2, "INCONCLUSIVE") if proof == "admission" else (JUSTIFIED, "SUPPORTED")
    base.result(experiment, metrics, decision=decision)  # une preuve de remplacement ne lève rien
    assert any("invalidé depuis l'admission" in reason for reason in base.blocked())
    refused = base.both(S.OFFENSIVE_QUALIFIED, base.explored, base.confirmed)
    assert refused is not None
    assert base.both(S.SUSPENDED) is None
    assert base.blocked() == ()
    cited = (base.explored, base.confirmed)
    assert base.both(S.DEMO_ADMITTED, *cited, reason="reprise\nrésultats invalidés : 1") is None
    assert base.blocked() == ()


def test_a_later_unsound_result_blocks_even_once_invalidated(base: Base) -> None:
    base.admit()
    base.invalidate(base.result(base.explored, {**GATE2, "costs_basis": DECLARED}))
    assert base.blocked() != ()


def test_a_later_run_that_fails_the_gate_blocks_and_a_sound_one_does_not(base: Base) -> None:
    base.admit()
    base.result(base.explored, GATE2)
    assert base.blocked() == ()
    base.result(base.explored, JUSTIFIED)
    assert base.blocked() != ()


def named(item: ExperimentResult) -> str:
    return f"expérience {item.experiment_id} : résultat {item.result_id}"


def withdrawn(proof: Callable[[Base], ExperimentResult]) -> Callable[[Base], str]:
    """La preuve tombe et un résultat sain la remplace : le motif nomme celle qui est tombée."""

    def act(base: Base) -> str:
        item = proof(base)
        base.invalidate(item)
        decision = "SUPPORTED" if item is base.conclusion else "INCONCLUSIVE"
        base.result(item.experiment_id, GATE2 if item is base.execution else JUSTIFIED, decision=decision)
        return f"{named(item)} invalidé depuis l'admission"

    return act


def added(metrics: Mapping[str, Any], defect: str) -> Callable[[Base], str]:
    return lambda base: f"{named(base.result(base.explored, metrics))} : {defect}"


CAUSES: dict[str, Callable[[Base], str]] = {
    "preuve de l'admission invalidée": withdrawn(lambda base: base.execution),
    "preuve de la candidature invalidée": withdrawn(lambda base: base.conclusion),
    "coûts déclarés": added({**GATE2, "costs_basis": DECLARED}, "coûts déclarés, non mesurés"),
    "mesure non justifiée": added({**GATE2, "server_day_measured": False}, UNJUSTIFIED),
    "porte 2 manquée": added(JUSTIFIED, "porte 2 non satisfaite"),
}


@pytest.mark.parametrize("cause", list(CAUSES))
def test_the_base_names_the_result_that_blocks(base: Base, cause: str) -> None:
    base.admit()
    expected = CAUSES[cause](base)
    assert base.shown_block() == expected
    refused = base.both(S.OFFENSIVE_QUALIFIED, base.explored, base.confirmed)
    assert refused is not None and expected in refused


def test_a_defect_withdrawn_later_is_still_named(base: Base) -> None:
    base.admit()
    unsound = base.result(base.explored, {**GATE2, "costs_basis": DECLARED})
    base.invalidate(unsound)
    assert base.shown_block().startswith(named(unsound))


def test_the_proof_of_a_qualification_is_named_too(base: Base) -> None:
    extra = base.experiment()
    proof = base.result(extra, JUSTIFIED)
    base.admit()
    assert base.both(S.OFFENSIVE_QUALIFIED, base.explored, base.confirmed, extra) is None
    base.invalidate(proof)
    assert base.shown_block() == f"{named(proof)} invalidé depuis l'admission"


def unguarded_admission(base: Base, *cited: UUID, reason: str = "motif") -> None:
    """Admission écrite avant que la règle ne se durcisse : le déclencheur est absent le temps de l'écrire."""
    for state in ("DISABLE", "ENABLE"):
        with base.db.engine.begin() as connection:
            connection.execute(text(f"ALTER TABLE lab.strategy_status_changes {state} TRIGGER y_admission_evidence"))
        if state == "DISABLE":
            assert base.directly(S.DEMO_ADMITTED, *cited, reason=reason) is None


@pytest.mark.parametrize(
    ("metrics", "defect"),
    [
        ({**GATE2, "costs_basis": DECLARED}, "coûts déclarés, non mesurés"),
        (without("server_day_measured"), UNJUSTIFIED),
    ],
)
def test_a_rule_hardened_later_names_the_result_it_refuses(base: Base, metrics: Mapping[str, Any], defect: str) -> None:
    extra = base.experiment()
    unsound = base.result(extra, metrics)
    unguarded_admission(base, base.explored, base.confirmed, extra)
    assert base.shown_block() == f"{named(unsound)} : {defect}"


def test_a_gate_hardened_later_names_the_run_that_misses_it(base: Base) -> None:
    extra = base.experiment()
    missed = base.result(extra, JUSTIFIED)
    unguarded_admission(base, extra)
    assert base.shown_block() == f"{named(missed)} : porte 2 non satisfaite"


def test_a_missing_count_is_the_reason_when_nothing_happened_since(base: Base) -> None:
    base.invalidate(base.result(base.explored, JUSTIFIED))
    unguarded_admission(base, base.explored, base.confirmed)
    assert base.shown_block() == "le motif signé doit porter la ligne « résultats invalidés : 1 »"


def test_suspending_and_retiring_stay_possible_with_refused_proofs(base: Base) -> None:
    base.admit()
    base.invalidate(base.execution)
    assert base.both(S.SUSPENDED) is None
    assert base.both(S.RETIRED) is None


# --- course et droits -----------------------------------------------------------------------------------------------


def test_an_invalidation_in_flight_is_waited_for_and_seen(base: Base) -> None:
    """L'invalidation tient le verrou de l'expérience : l'admission directe attend sa fin, puis la voit."""
    withdrawn = base.build(
        base.explored, {}, status="INVALIDATED", supersedes_result_id=base.execution.result_id, cost_scenarios=()
    )
    found: list[str | None] = []
    writer = threading.Thread(
        target=lambda: found.append(base.directly(S.DEMO_ADMITTED, base.explored, base.confirmed))
    )
    with base.db.as_role("tia_lab").begin() as connection:
        insert_row(connection, "results", withdrawn, {"run_id": None, "data_origin": "EXTERNAL_HISTORICAL"})
        writer.start()
        writer.join(2)
        assert writer.is_alive()
    writer.join(30)
    assert len(found) == 1 and found[0] is not None and "preuves refusées" in found[0]


NAMES = sorted(signature.split("(")[0].removeprefix("lab.") for signature in MIGRATION.FUNCTIONS)


def test_only_the_owner_connection_may_call_the_judgement(base: Base) -> None:
    with base.ops.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT p.proname, p.prosecdef, coalesce(p.proconfig, ARRAY[]::text[]),"
                " has_function_privilege('public', p.oid, 'EXECUTE'),"
                " has_function_privilege('tia_ops', p.oid, 'EXECUTE'),"
                " has_function_privilege('tia_lab', p.oid, 'EXECUTE')"
                " FROM pg_proc AS p WHERE p.pronamespace = 'lab'::regnamespace AND p.proname = ANY(:names)"
            ),
            {"names": NAMES},
        ).all()
    assert sorted(row[0] for row in rows) == NAMES and len(NAMES) == 22
    for name, definer, config, public, ops, lab in rows:
        assert (definer, public, ops, lab) == (False, False, True, False), name
        assert config == ["search_path=pg_catalog, lab, pg_temp"], name


# --- lecture du service de contrôle ---------------------------------------------------------------------------------

READ = "SELECT * FROM tia.read_status_journal(:s, :v)"


def journal_rows(engine: Engine, strategy: StrategySpec) -> list[Any]:
    with engine.connect() as connection:
        found = connection.execute(text(READ), {"s": strategy.strategy_id, "v": strategy.version})
        return list(found.all())


def test_the_control_service_reads_the_journal_and_its_block_in_one_call(base: Base) -> None:
    base.admit()
    control = base.db.as_role("tia_control")
    rows = journal_rows(control, base.strategy)
    assert [row.seq for row in rows] == [0, 1, 2]
    assert {row.spec_sha256 for row in rows} == {unsigned_sha256(base.strategy)}
    assert {row.registered_horizon for row in rows} == {base.strategy.horizon.value}
    assert [row.entry_block for row in rows] == ["", "", ""]
    journal = [
        JournalRow(
            change_id=row.change_id,
            seq=row.seq,
            previous_change_id=row.previous_change_id,
            payload=row.payload,
            owner_decision_id=row.owner_decision_id,
            owner_envelope=row.owner_envelope,
            owner_envelope_sha256=row.owner_envelope_sha256,
        )
        for row in rows
    ]
    status = verify_status_journal(base.strategy.strategy_id, base.strategy.version, journal, rows[0].spec_sha256, KEYS)
    assert status.status is S.DEMO_ADMITTED and not status.degraded

    base.invalidate(base.execution)  # la preuve tombe : le blocage paraît sans nouvelle ligne au journal
    after = journal_rows(control, base.strategy)
    assert [row.change_id for row in after] == [row.change_id for row in rows]
    assert [bool(row.entry_block) for row in after] == [False, False, True]

    unknown = base.strategy.model_copy(update={"version": "9.9.9"})
    assert journal_rows(control, unknown) == []


# Tous les rôles du dépôt sauf le propriétaire du schéma : un rôle ajouté plus tard entre ici de lui-même.
OTHER_ROLES = sorted({*r.ALL_SERVICE_ROLES, r.SPEND_WRITER} - {"tia_control"})


def test_the_right_to_read_it_names_the_control_service_and_nobody_else(base: Base) -> None:
    """Droits accordés (``PUBLIC`` y paraîtrait sous « - »), puis droits effectifs, appartenances comprises."""
    with base.ops.connect() as connection:
        granted = connection.execute(
            text("SELECT a.grantee::regrole::text FROM pg_proc AS p, aclexplode(p.proacl) AS a"
                 " WHERE p.oid = 'tia.read_status_journal(text, text)'::regprocedure ORDER BY 1")
        ).scalars().all()  # fmt: skip
        effective = {
            role: connection.execute(
                text("SELECT has_function_privilege(:role, 'tia.read_status_journal(text, text)', 'EXECUTE')"),
                {"role": role},
            ).scalar_one()
            for role in ("public", "tia_control", *OTHER_ROLES)
        }
    assert sorted(granted) == ["tia_control", r.OWNER_ROLE]
    assert [role for role, allowed in effective.items() if allowed] == ["tia_control"]
    assert {"tia_exec", "tia_ui", "tia_agent", "tia_strategy", "tia_lab", "tia_ops", "tia_models", "tia_sources",
            "tia_spend_admin"} <= set(OTHER_ROLES)  # fmt: skip


def test_only_the_control_service_reads_it_and_gains_nothing_else(base: Base) -> None:
    with base.ops.connect() as connection:
        definer, volatility, config = connection.execute(
            text("SELECT p.prosecdef, p.provolatile::text, p.proconfig FROM pg_proc AS p"
                 " WHERE p.oid = 'tia.read_status_journal(text, text)'::regprocedure")
        ).one()  # fmt: skip
        usage = connection.execute(text("SELECT has_schema_privilege('tia_control', 'lab', 'USAGE')")).scalar_one()
    assert (definer, volatility, config) == (True, "s", ["search_path=pg_catalog, tia, pg_temp"])
    assert usage is False
    for role in OTHER_ROLES:
        with pytest.raises(DBAPIError, match="permission denied"):
            journal_rows(base.db.as_role(role), base.strategy)
    for query in ("SELECT 1 FROM lab.results", "SELECT 1 FROM lab.strategy_status_changes"):
        with pytest.raises(DBAPIError, match="permission denied"), base.db.as_role("tia_control").connect() as c:
            c.execute(text(query))


# --- montée ---------------------------------------------------------------------------------------------------------


def test_the_migration_refuses_a_base_that_already_holds_a_refused_admission(pg_db: PgTestDatabase) -> None:
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, MIGRATION.revision, environment_kind=EnvironmentKind.SIMULATION)
        migrate.downgrade(engine, BEFORE)
        assert refused_admission(engine) == 1
        with pytest.raises(DBAPIError, match="reprise distincte requise"):
            migrate.upgrade(engine, MIGRATION.revision, environment_kind=EnvironmentKind.SIMULATION)
        assert migrate.current_revision(engine) == BEFORE


def test_the_migration_waits_for_an_admission_being_written_then_refuses_it(pg_db: PgTestDatabase) -> None:
    """Sans verrou avant le compte, cette admission lui échapperait et resterait en base, jamais jugée."""
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, BEFORE, environment_kind=EnvironmentKind.SIMULATION)
        failures: list[BaseException] = []

        def climb() -> None:
            try:
                migrate.upgrade(engine, MIGRATION.revision, environment_kind=EnvironmentKind.SIMULATION)
            except DBAPIError as error:
                failures.append(error)

        climber = threading.Thread(target=climb)
        with admission_being_written(engine):
            climber.start()
            climber.join(2)
            assert climber.is_alive()
        climber.join(60)
        assert not climber.is_alive()
        assert len(failures) == 1 and "reprise distincte requise" in str(failures[0])
        assert migrate.current_revision(engine) == BEFORE


def refused_admission(engine: Engine) -> int:
    with admission_being_written(engine):
        pass
    with engine.connect() as connection:
        return int(
            connection.execute(
                text("SELECT count(*) FROM lab.strategy_status_changes WHERE to_status = 'DEMO_ADMITTED'")
            ).scalar_one()
        )


@contextmanager
def admission_being_written(engine: Engine) -> Iterator[None]:
    """Une admission sans preuve, possible avant cette migration ; écrite par le propriétaire des objets. Sa
    transaction reste ouverte pendant le bloc et se termine avec lui."""
    registry = PgLabRegistry(engine)
    strategy = StrategySpec.model_validate(strategy_data(version="1.0.0", parent_version=None))
    registry.add_dataset(dataset())
    registry.add_strategy(strategy)
    spec = ExperimentSpec.model_validate(
        spec_data(
            datasets=(ref_of(dataset()),), registered_at=datetime.now(UTC), futility_rule="none", family="fam-montee"
        )
    )
    registry.register_experiment(spec)
    now = datetime.now(UTC)
    previous: StrategyStatusChange | None = None
    for target, by in ((S.DRAFT, "LAB_AGENT"), (S.DEMO_ADMITTED, "OWNER")):
        item = StrategyStatusChange(
            change_id=uuid4(),
            strategy_id=strategy.strategy_id,
            version=strategy.version,
            from_status=previous.to_status if previous else None,
            to_status=target,
            decided_at=now,
            decided_by=by,
            reason="avant la migration",
            evidence_experiment_ids=(spec.experiment_id,) if by == "OWNER" else (),
        )
        if by == "LAB_AGENT":
            raw(engine, "strategy_status_changes", item, {"previous_change_id": None})
            previous = item
            continue
        assert previous is not None
        decision = StrategyStatusDecision(
            decision_id=uuid4(),
            issued_at=now - timedelta(hours=1),
            valid_from=now - timedelta(hours=1),
            valid_until=now + timedelta(hours=1),
            strategy_id=item.strategy_id,
            version=item.version,
            strategy_spec_sha256=unsigned_sha256(strategy),
            previous_change_id=previous.change_id,
            from_status=item.from_status,
            to_status=item.to_status,
            reason=item.reason,
            evidence_experiment_ids=item.evidence_experiment_ids,
        )
        stored = seal(decision, KEY, "owner-2026", now).model_dump_json()
        with engine.begin() as connection:
            insert_row(
                connection,
                "strategy_status_changes",
                item,
                {
                    "previous_change_id": previous.change_id,
                    "owner_decision_id": decision.decision_id,
                    "owner_envelope": stored,
                    "owner_envelope_sha256": hashlib.sha256(stored.encode()).hexdigest(),
                },
            )
            connection.execute(
                text("INSERT INTO lab.strategy_status_evidence VALUES (:c, :e)"),
                {"c": item.change_id, "e": spec.experiment_id},
            )
            yield
