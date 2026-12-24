"""Mandat d'une session **simulée** : enregistré sur une base ``SIMULATION`` seulement, pour un seul compte de session.

Sur une base ``OPERATIONAL``, un mandat de démo ne vise que des comptes ``xm-demo-*`` : rien ne change. Le type vient de
la base ; un appelant qui l'oublie obtient la règle ``OPERATIONAL``. Un refus n'écrit rien au registre.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import ValidationError

from tests.factories import NOW, mandate
from tests.simulation_support import KEYS, SESSION, session_mandate, signed
from traderia.config import DocumentRefusedError, check_applicable, verify_document
from traderia.config.loading import load_yaml_model
from traderia.config.simulation_service import load_simulation_service
from traderia.control.registry import DocumentRegistry, mandate_registry
from traderia.core.contracts import LossBudget, Mandate, TradingMode
from traderia.core.provenance import EnvironmentKind
from traderia.core.safety import RealTradingLockedError
from traderia.core.signing import SignatureError

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
OPERATIONAL, SIMULATION = EnvironmentKind.OPERATIONAL, EnvironmentKind.SIMULATION
MIXED = ("xm-demo-a", SESSION)


def registry(tmp_path: Path, kind: EnvironmentKind) -> DocumentRegistry[Mandate]:
    return mandate_registry(tmp_path / "mandates.jsonl", environment=kind)


def refused(target: DocumentRegistry[Mandate], document: Mandate, reason: str) -> None:
    with pytest.raises(DocumentRefusedError, match=reason):
        target.register(signed(document), KEYS, now=NOW)
    assert target.entries() == []


# --- ce qui passe -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", [SESSION, "sim-s99"])
def test_a_session_mandate_is_registered_on_a_simulation_base(tmp_path: Path, name: str) -> None:
    target = registry(tmp_path, SIMULATION)
    target.register(signed(session_mandate(name)), KEYS, now=NOW)
    in_force = target.active(name, NOW)
    assert in_force is not None
    assert in_force.account_refs == (name,)


def test_the_shipped_example_is_a_session_mandate_under_the_common_conditions(tmp_path: Path) -> None:
    """Seuls l'identité de la session et la stratégie suivie changent : aucune condition n'est choisie ici."""
    example = load_yaml_model(ROOT / "config/ops/simulation-mandate.example.yaml", Mandate)
    check_applicable(example, NOW, environment=SIMULATION)
    with pytest.raises(DocumentRefusedError):
        check_applicable(example, NOW)
    registry(tmp_path, SIMULATION).register(signed(example), KEYS, now=NOW)

    model = load_yaml_model(ROOT / "config/demo/mandates/m1-demo.example.yaml", Mandate)
    changed = {name for name in Mandate.model_fields if getattr(example, name) != getattr(model, name)}
    assert changed == {"mandate_id", "account_refs", "allowed_strategies"}
    followed = load_simulation_service(ROOT / "config/ops/simulation-service.yaml").strategy
    assert (example.mandate_id, example.account_refs) == (SESSION, (SESSION,))
    assert example.allowed_strategies == (followed.strategy_id,)
    assert followed.horizon in example.holding.allowed_horizons
    assert example.valid_from > NOW  # signé tel quel, il refuse le démarrage : la date est à choisir


def test_several_sessions_are_registered_in_advance(tmp_path: Path) -> None:
    target = registry(tmp_path, SIMULATION)
    for name in ("sim-s01", "sim-s02", "sim-s03"):
        target.register(signed(session_mandate(name)), KEYS, now=NOW)
    assert [entry.doc_id for entry in target.in_force_entries(NOW)] == ["sim-s01", "sim-s02", "sim-s03"]


@pytest.mark.parametrize("declared", [{}, {"environment": OPERATIONAL}])
def test_an_xm_mandate_is_registered_as_before_on_an_operational_base(tmp_path: Path, declared: dict[str, Any]) -> None:
    target = mandate_registry(tmp_path / "mandates.jsonl", **declared)
    target.register(signed(mandate()), KEYS, now=NOW)
    assert target.active("m1-demo", NOW) is not None


# --- ce qui reste refusé ----------------------------------------------------------------------------------------------


def test_a_session_mandate_is_refused_on_an_operational_base(tmp_path: Path) -> None:
    refused(registry(tmp_path, OPERATIONAL), session_mandate(), "xm-demo-")


def test_a_caller_that_says_nothing_gets_the_operational_rule(tmp_path: Path) -> None:
    refused(mandate_registry(tmp_path / "mandates.jsonl"), session_mandate(), "xm-demo-")
    with pytest.raises(DocumentRefusedError, match="xm-demo-"):
        check_applicable(session_mandate(), NOW)
    with pytest.raises(DocumentRefusedError, match="xm-demo-"):
        verify_document(signed(session_mandate()), Mandate, KEYS, now=NOW)


def test_an_xm_mandate_is_refused_on_a_simulation_base(tmp_path: Path) -> None:
    refused(registry(tmp_path, SIMULATION), mandate(), "compte de session")


@pytest.mark.parametrize("kind", [OPERATIONAL, SIMULATION])
def test_a_mandate_that_mixes_both_kinds_is_refused_everywhere(tmp_path: Path, kind: EnvironmentKind) -> None:
    refused(registry(tmp_path, kind), session_mandate(account_refs=MIXED), "compte")


def test_a_session_mandate_names_one_account_only(tmp_path: Path) -> None:
    refused(registry(tmp_path, SIMULATION), session_mandate(account_refs=("sim-s01", "sim-s02")), "un seul compte")


@pytest.mark.parametrize("name", ["sim-s00", "sim-fake", "sim-s1", "sim-s001"])
def test_another_simulated_name_is_not_a_session(tmp_path: Path, name: str) -> None:
    refused(registry(tmp_path, SIMULATION), session_mandate(name), "compte de session")


def test_the_mandate_carries_the_name_of_its_session(tmp_path: Path) -> None:
    """P3 : un seul nom pour le compte, le mandat et la session."""
    refused(registry(tmp_path, SIMULATION), session_mandate(mandate_id="sim-s02"), "nom de sa session")


@pytest.mark.parametrize("budget", [LossBudget(), LossBudget(per_cycle_usd=Decimal(5))])
def test_a_session_mandate_fixes_its_total_loss_budget(tmp_path: Path, budget: LossBudget) -> None:
    """P2 : sans montant total, « budget épuisé » n'arriverait jamais."""
    refused(registry(tmp_path, SIMULATION), session_mandate(loss_budget=budget), "budget total")


def test_an_expired_session_mandate_is_refused(tmp_path: Path) -> None:
    past = session_mandate(valid_from=NOW - timedelta(days=2), valid_until=NOW)
    refused(registry(tmp_path, SIMULATION), past, "expiré")


def test_only_the_owner_key_signs_a_session_mandate(tmp_path: Path) -> None:
    target, other = registry(tmp_path, SIMULATION), Ed25519PrivateKey.generate()
    with pytest.raises(SignatureError):
        target.register(signed(session_mandate(), signer=other), KEYS, now=NOW)
    with pytest.raises(ValidationError, match="owner-"):  # l'enveloppe elle-même le refuse
        signed(session_mandate(), key_id="gate-2026")
    assert target.entries() == []


@pytest.mark.parametrize("kind", [OPERATIONAL, SIMULATION])
@pytest.mark.parametrize("name", [SESSION, "xm-real-test"])
def test_a_real_mandate_stays_locked_on_every_base(kind: EnvironmentKind, name: str) -> None:
    """Objet de contrat seulement : jamais signé, jamais enregistré."""
    real = session_mandate(name, mode=TradingMode.REAL)
    with pytest.raises(RealTradingLockedError):
        check_applicable(real, NOW, environment=kind)
