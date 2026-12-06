"""Les exemples de mandats restent valides au regard du contrat Mandate."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from traderia.core.contracts import (
    DEFAULT_EVALUATION_WINDOWS,
    EvaluationWindows,
    FinancialCycle,
    Mandate,
    ProfitOption,
    SizingBase,
)

MANDATES = sorted((Path(__file__).resolve().parents[2] / "config" / "demo" / "mandates").glob("*.example.yaml"))


@pytest.mark.parametrize("path", MANDATES, ids=lambda p: p.name)
def test_example_mandate_is_valid_dated_and_expiring(path: Path) -> None:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    m = Mandate.model_validate(data)
    assert m.mode.value == "DEMO"
    assert m.issued_at <= m.valid_from < m.valid_until
    assert m.version == 1 and m.supersedes_version is None
    assert "signature" not in data and "signed_by" not in data, "la signature vit dans l'enveloppe (ADR 0023)"


def test_there_are_example_mandates() -> None:
    assert len(MANDATES) >= 2


CONFIG = Path(__file__).resolve().parents[2] / "config"


def test_evaluation_windows_config_matches_contract_defaults() -> None:
    data = yaml.safe_load((CONFIG / "control" / "evaluation_windows.yaml").read_text(encoding="utf-8"))
    assert EvaluationWindows.model_validate(data) == DEFAULT_EVALUATION_WINDOWS


def test_shadow_variants_are_valid() -> None:
    data = yaml.safe_load((CONFIG / "demo" / "shadow.example.yaml").read_text(encoding="utf-8"))
    cycles = [FinancialCycle.model_validate(c) for c in data["cycles"]]
    assert {c.kind.value for c in cycles} == {"WEEKLY", "MONTHLY", "CUSTOM", "CONTINUOUS"}
    assert all(ProfitOption(o) is not ProfitOption.PROPOSE_WITHDRAWAL for o in data["profit_options_on_target"])
    assert {SizingBase(b) for b in data["sizing_bases"]}
