"""Le mandat de recette vise le terminal R, jamais A (politique par terminal, V25 ; hypothèse H-ACCOUNT-R-REF) : A
observe et ne trade jamais. Aucun mandat d'exemple qui autorise les ordres de recette ne nomme le compte A."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from traderia.core.contracts.control import Mandate
from traderia.core.contracts.enums import Approach

pytestmark = pytest.mark.contract

MANDATES = Path(__file__).resolve().parents[2] / "config" / "demo" / "mandates"
ACCOUNT_A = "xm-demo-a"
ACCOUNT_R = "xm-demo-r"  # H-ACCOUNT-R-REF


def load(path: Path) -> Mandate:
    return Mandate.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def test_the_acceptance_mandate_targets_terminal_r_only() -> None:
    mandate = load(MANDATES / "acceptance-demo.example.yaml")
    assert mandate.account_refs == (ACCOUNT_R,)
    assert Approach.ACCEPTANCE_TEST in mandate.allowed_approaches


def test_no_example_mandate_allows_acceptance_orders_on_account_a() -> None:
    for path in sorted(MANDATES.glob("*.example.yaml")):
        mandate = load(path)
        if Approach.ACCEPTANCE_TEST in mandate.allowed_approaches:
            assert ACCOUNT_A not in mandate.account_refs, path.name
