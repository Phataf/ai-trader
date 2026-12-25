"""Une preuve d'admission retirée ferme les entrées, jamais les sorties (ADR 0036, amendement 1, § 4)."""

from __future__ import annotations

import ast
import dataclasses
from decimal import Decimal
from pathlib import Path as FilePath
from typing import Any

import pytest

from tests.control_path_support import Path
from tests.factories import intent, mandate
from tests.fault.test_exit_while_entry_blocked import close_everything, holding
from tests.unit.test_risk_rules import status
from traderia.control.exits import ExitStep
from traderia.control.risk import rules
from traderia.control_service.outcomes import Judged
from traderia.core.contracts import RiskLimits, ValidationStatus
from traderia.core.status_journal import VerifiedStatus

pytestmark = pytest.mark.fault

SOURCE = FilePath(__file__).resolve().parents[2] / "src" / "traderia"
PROOF = "expérience 01890000-0000-7000-8000-000000000001 : résultat invalidé depuis l'admission"


def withdrawn(value: ValidationStatus = ValidationStatus.DEMO_ADMITTED) -> VerifiedStatus:
    return dataclasses.replace(status(value), entry_block=(PROOF,))


def status_check(path: Path) -> Any:
    judged = path.judge()
    assert isinstance(judged, Judged)
    (check,) = [c for c in judged.risk.checks if c.rule_id == rules.RULE_STATUS]
    return check


def test_a_withdrawn_proof_refuses_the_entry_and_lets_every_exit_leave(monkeypatch: pytest.MonkeyPatch) -> None:
    path = holding()
    assert status_check(path).passed
    monkeypatch.setattr(path, "verified_status", lambda *_: withdrawn())
    path.quote("2000.50")
    check = status_check(path)
    assert not check.passed and "preuve d'admission retirée" in check.detail
    (held,) = path.broker.positions()
    path.dispatcher().dispatch(path.tightening(held, "1999.00"))  # resserrer un stop reste permis
    (held,) = path.broker.positions()
    assert held.stop_loss == Decimal("1999.00")
    assert close_everything(path) is ExitStep.DONE
    assert path.broker.positions() == ()


@pytest.mark.parametrize("offensive", [False, True])
def test_the_rule_names_its_own_reason_even_for_a_qualified_strategy(offensive: bool) -> None:
    chosen = mandate(limits=RiskLimits(risk_per_trade=Decimal("0.05"))) if offensive else mandate()
    assert chosen.offensive is offensive
    blocked = withdrawn(ValidationStatus.OFFENSIVE_QUALIFIED)
    source = intent().source
    found = rules.check_strategy_status(status=blocked, source=source, mandate=chosen, certificate_verified=True)
    assert not found.passed
    assert "preuve d'admission retirée" in found.detail and "intégrité" not in found.detail


def test_every_caller_of_the_journal_check_fills_the_block() -> None:
    """``verify_status_journal`` laisse ``entry_block`` vide sans lire aucune preuve : un nouvel appelant qui l'oublie
    laisserait passer une entrée en silence. Chaque fichier appelant écrit donc ce champ lui-même."""
    callers = {
        file.relative_to(SOURCE).as_posix()
        for file in SOURCE.rglob("*.py")
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and (getattr(node.func, "id", None) or getattr(node.func, "attr", None)) == "verify_status_journal"
    }
    assert "lab/registry/store.py" in callers
    fills = {
        file.relative_to(SOURCE).as_posix()
        for file in SOURCE.rglob("*.py")
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8")))
        if isinstance(node, ast.keyword) and node.arg == "entry_block"
    }
    assert callers <= fills, sorted(callers - fills)
