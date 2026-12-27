"""Le registre juge les preuves avant d'écrire une décision et à chaque lecture d'un statut (ADR 0036, amendement 1).

Sans base : le registre fictif rend des lignes, il ne prouve aucune requête. Les requêtes sont jouées par la CI sur
PostgreSQL. Les décisions, elles, sont réellement signées par une clé d'essai et réellement vérifiées."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import Engine

from tests.unit.test_lab_admission import (
    ADMITTED,
    GATE2,
    JUSTIFIED,
    OFFENSIVE,
    RETIRED,
    STRATEGY,
    SUSPENDED,
    World,
    execution,
    sound_world,
)
from traderia.core.contracts import SignedEnvelope, StrategyStatusDecision, ValidationStatus
from traderia.core.contracts.lab import StrategyStatusChange
from traderia.core.signing import seal
from traderia.core.status_journal import VerifiedStatus
from traderia.lab.registry import DataExposure, InstrumentRef, unsigned_sha256
from traderia.lab.registry.admission import StatusEntry
from traderia.lab.registry.errors import LabRegistryError
from traderia.lab.registry.status import OwnerDecisionRefusedError
from traderia.lab.registry.store import PgLabRegistry

pytestmark = pytest.mark.unit

KEY = Ed25519PrivateKey.generate()  # clé d'essai, créée à chaque session
KEYS = {"owner-2026": KEY.public_key()}


class Registry(PgLabRegistry):
    """Lignes tirées du registre fictif ; toute écriture de statut va dans son journal."""

    def __init__(self, world: World) -> None:
        super().__init__(cast(Engine, None))
        self.world = world
        self.owner: dict[UUID, Mapping[str, Any]] = {}
        self.runs = [uuid4() for _ in range(99)]
        self.read: list[str] = []

    def _rows(self, sql: str, params: Mapping[str, Any] | None = None) -> list[Any]:
        table = sql.split(" FROM lab.")[1].split(" ", maxsplit=1)[0]
        self.read.append(table)
        asked = dict(params or {})
        if table == "strategy_status_changes":
            rows = self._changes()
            return rows[-1:] if "LIMIT 1" in sql else rows
        if table == "strategies":
            return [SimpleNamespace(payload=STRATEGY.model_dump_json(), payload_sha256=unsigned_sha256(STRATEGY))]
        if table == "experiments":
            return [
                SimpleNamespace(payload=s.model_dump_json()) for i, s in self.world.specs.items() if i in asked["ids"]
            ]
        numbered = list(zip(self.runs, self.world.results, strict=False))
        if table == "results":
            return [
                SimpleNamespace(
                    payload=r.result.model_dump_json(), run_id=run if r.exposed else None, recorded_at=r.recorded_at
                )
                for run, r in numbered
                if r.result.experiment_id in asked["ids"]
            ]
        assert table == "data_exposures"
        return [
            SimpleNamespace(run_id=run, payload=self._exposure(run, r.result.experiment_id, period).model_dump_json())
            for run, r in numbered
            for period in r.exposed
            if run in asked["runs"]
        ]

    def _changes(self) -> list[Any]:
        rows, previous = [], None
        for seq, entry in enumerate(self.world.journal):
            signed = self.owner.get(entry.change.change_id, {})
            columns = ("owner_decision_id", "owner_envelope", "owner_envelope_sha256")
            rows.append(
                SimpleNamespace(
                    change_id=entry.change.change_id,
                    seq=seq,
                    previous_change_id=previous,
                    payload=entry.change.model_dump_json(),
                    recorded_at=entry.recorded_at,
                    **{name: signed.get(name) for name in columns},
                )
            )
            previous = entry.change.change_id
        return rows

    @staticmethod
    def _exposure(run: UUID, experiment: UUID, period: tuple[str, str]) -> DataExposure:
        return DataExposure.model_validate(
            {
                "exposure_id": uuid4(),
                "exposed_at": period[1],
                "role": "EXPLORATION",
                "experiment_id": experiment,
                "run_id": run,
                "datasets": ("ext-m1-metals-fx@1.0.0",),
                "instruments": (InstrumentRef(price_source="ext-public-feed", symbol="EURUSD"),),
                "start": period[0],
                "end": period[1],
                "data_origins": ("EXTERNAL_HISTORICAL",),
            }
        )

    def _status(self, change: StrategyStatusChange, previous: UUID | None, owner: Mapping[str, Any] | None) -> None:
        self.owner[change.change_id] = dict(owner or {})
        self.world.journal.append(StatusEntry(change, self.world.now))

    def sign(self, target: ValidationStatus, *cited: UUID, reason: str = "motif") -> SignedEnvelope:
        now, head = self.world.now, self.world.journal[-1].change
        decision = StrategyStatusDecision(
            decision_id=uuid4(),
            issued_at=now - timedelta(hours=1),
            valid_from=now - timedelta(hours=1),
            valid_until=now + timedelta(hours=1),
            strategy_id=STRATEGY.strategy_id,
            version=STRATEGY.version,
            strategy_spec_sha256=unsigned_sha256(STRATEGY),
            previous_change_id=head.change_id,
            from_status=head.to_status,
            to_status=target,
            reason=reason,
            evidence_experiment_ids=cited,
            certificate_ref="a" * 64 if target is OFFENSIVE else None,
        )
        return seal(decision, KEY, "owner-2026", now)

    def decide(self, target: ValidationStatus, *cited: UUID, reason: str = "motif") -> None:
        self.world.tick()
        self.record_owner_status(self.sign(target, *cited, reason=reason), KEYS, self.world.now)

    def status(self) -> VerifiedStatus:
        return self.verified_status(STRATEGY.strategy_id, STRATEGY.version, KEYS)


@pytest.fixture
def lab() -> Registry:
    return Registry(sound_world())


@pytest.fixture
def proofs(lab: Registry) -> tuple[UUID, UUID]:
    return lab.world.explored, lab.world.confirmed


def test_a_sound_admission_is_written_and_read_without_a_block(lab: Registry, proofs: tuple[UUID, UUID]) -> None:
    lab.decide(ADMITTED, *proofs)
    status = lab.status()
    assert (status.status, status.entry_block, status.degraded) == (ADMITTED, (), False)
    lab.decide(OFFENSIVE, *proofs)
    assert (lab.status().status, lab.status().entry_block) == (OFFENSIVE, ())


def test_a_refused_proof_writes_nothing_even_signed(lab: Registry, proofs: tuple[UUID, UUID]) -> None:
    declared = lab.world.experiment()
    lab.world.result(declared, {**GATE2, "costs_basis": "DECLARED_NOT_MEASURED"})
    before = list(lab.world.journal)
    with pytest.raises(OwnerDecisionRefusedError, match="coûts déclarés"):
        lab.decide(ADMITTED, *proofs, declared)
    with pytest.raises(OwnerDecisionRefusedError, match="porte 2 non satisfaite"):
        lab.decide(ADMITTED, lab.world.confirmed)
    assert lab.world.journal == before


def test_the_period_really_read_is_compared(lab: Registry, proofs: tuple[UUID, UUID]) -> None:
    """La région écrite dans le résultat ne suffit pas : l'exposition consignée de son exécution la contredit."""
    other = lab.world.experiment()
    lab.world.result(other, GATE2, exposed=[("2022-01-04T00:00:00Z", "2025-01-01T00:00:00Z")])
    with pytest.raises(OwnerDecisionRefusedError, match="porte 2 non satisfaite"):
        lab.decide(ADMITTED, other, lab.world.confirmed)


def test_an_invalidated_proof_blocks_until_a_new_signed_admission(lab: Registry, proofs: tuple[UUID, UUID]) -> None:
    lab.decide(ADMITTED, *proofs)
    lab.world.invalidate(execution(lab.world, lab.world.explored))
    lab.world.result(lab.world.explored, GATE2)
    status = lab.status()
    assert status.status is ADMITTED and not status.degraded
    assert any("invalidé depuis l'admission" in reason for reason in status.entry_block)
    with pytest.raises(OwnerDecisionRefusedError, match="admission en vigueur bloquée"):
        lab.decide(OFFENSIVE, *proofs)
    lab.decide(SUSPENDED)
    assert lab.status().entry_block == ()  # le statut seul interdit déjà les entrées
    with pytest.raises(OwnerDecisionRefusedError, match="résultats invalidés : 1"):
        lab.decide(ADMITTED, *proofs)
    lab.decide(ADMITTED, *proofs, reason="reprise\nrésultats invalidés : 1")
    assert (lab.status().status, lab.status().entry_block) == (ADMITTED, ())


@pytest.mark.parametrize("target", [SUSPENDED, RETIRED])
def test_suspending_or_retiring_reads_no_proof(
    lab: Registry, proofs: tuple[UUID, UUID], target: ValidationStatus
) -> None:
    lab.decide(ADMITTED, *proofs)
    lab.world.invalidate(execution(lab.world, lab.world.explored))
    lab.read.clear()
    lab.decide(target)
    assert not {"results", "data_exposures", "experiments"} & set(lab.read)
    assert lab.status().status is target


def test_a_degraded_journal_admits_nothing_and_shows_no_proof(lab: Registry, proofs: tuple[UUID, UUID]) -> None:
    lab.decide(ADMITTED, *proofs)
    lab.decide(SUSPENDED)
    last = lab.world.journal[-1].change.change_id
    lab.owner[last] = {**lab.owner[last], "owner_envelope_sha256": "0" * 64}
    lab.read.clear()
    status = lab.status()
    assert status.degraded and status.entry_block == ()
    assert "results" not in lab.read
    with pytest.raises(OwnerDecisionRefusedError, match="intégrité du journal"):
        lab.decide(ADMITTED, *proofs)


def test_unreadable_proofs_make_the_status_unavailable(
    lab: Registry, proofs: tuple[UUID, UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le consommateur tient un statut illisible pour absent : ses entrées sont refusées."""
    lab.decide(ADMITTED, *proofs)
    monkeypatch.setattr(Registry, "strategy_versions", lambda self, strategy_id: [])
    with pytest.raises(LabRegistryError, match="absente du registre"):
        lab.status()


def test_a_status_without_admission_reads_no_proof(lab: Registry) -> None:
    assert lab.status().status is ValidationStatus.LAB_CANDIDATE
    assert "results" not in lab.read


def test_the_alert_names_the_proof_without_an_amount(
    lab: Registry, proofs: tuple[UUID, UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    alerts: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        "traderia.lab.registry.store._log", SimpleNamespace(critical=lambda event, **data: alerts.append((event, data)))
    )
    lab.decide(ADMITTED, *proofs)
    lab.status()
    assert alerts == []
    lab.world.result(lab.world.explored, {**JUSTIFIED, "costs_basis": "DECLARED_NOT_MEASURED"})
    lab.status()
    assert [event for event, _ in alerts] == ["lab_admission_evidence_withdrawn"]
    shown = str(alerts[0][1])
    assert str(lab.world.explored) in shown and "30.0" not in shown and "10.5" not in shown
