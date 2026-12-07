"""CLI ``traderia lab declare`` sans base : preuves recalculées, révisions, identifiants fixes, rôle DECLARED seul."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from traderia.cli import app as cli
from traderia.cli.lab import DeclarationError, plan_declarations, read_declarations
from traderia.lab.registry import EquivalenceIndex

REPO = Path(__file__).resolve().parents[2]
CADRAGE = REPO / "research/declarations/cadrage-ftmo.yaml"
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
runner = CliRunner()


def cadrage() -> dict[str, Any]:
    return read_declarations(CADRAGE, REPO)


def test_the_framing_file_declares_three_underlyings_and_two_prior_exposures() -> None:
    plan = plan_declarations(cadrage(), EquivalenceIndex(()), (), NOW)
    assert {(e.symbol, e.underlying, e.revision) for e in plan.equivalences} == {
        ("US500.cash", "index:SPX", 1),
        ("EURUSD", "fx:EUR/USD", 1),
        ("XAUUSD", "metal:XAU/USD", 1),
    }
    assert all(e.evidence_sha256 and e.declared_at == NOW for e in plan.equivalences)
    assert [(x.role, x.scope, x.claim) for x in plan.exposures] == [
        ("DECLARED", "PRICES", "MARKET"),
        ("DECLARED", "COSTS_ONLY", "TECHNICAL"),
    ]
    assert plan.exposures[0].start <= datetime(2025, 1, 2, tzinfo=UTC) < datetime(2026, 5, 16, tzinfo=UTC)
    assert plan.exposures[0].end >= datetime(2026, 5, 16, tzinfo=UTC)


def test_running_again_declares_nothing_twice() -> None:
    first = plan_declarations(cadrage(), EquivalenceIndex(()), (), NOW)
    again = plan_declarations(cadrage(), EquivalenceIndex(first.equivalences), first.exposures, NOW)
    assert again.equivalences == () and again.exposures == () and len(again.skipped) == 5


def test_a_new_underlying_becomes_the_next_revision_and_must_say_why() -> None:
    first = plan_declarations(cadrage(), EquivalenceIndex(()), (), NOW)
    data = cadrage()
    data["equivalences"] = [
        {**data["equivalences"][0], "underlying": "index:ES", "name_match_override_reason": "essai"}
    ]
    data["exposures"] = []
    nxt = plan_declarations(data, EquivalenceIndex(first.equivalences), (), NOW)
    assert [(e.underlying, e.revision) for e in nxt.equivalences] == [("index:ES", 2)]


def test_same_exposure_id_with_another_content_is_refused() -> None:
    first = plan_declarations(cadrage(), EquivalenceIndex(()), (), NOW)
    data = cadrage()
    data["exposures"][0] = {**data["exposures"][0], "end": "2026-06-01T00:00:00Z"}
    with pytest.raises(DeclarationError, match="autre contenu"):
        plan_declarations(data, EquivalenceIndex(first.equivalences), first.exposures, NOW)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda d: d["exposures"][0].update(role="CONFIRMATION"), "DECLARED seulement"),
        (lambda d: d["equivalences"][0].update(revision="3"), "viennent de la CLI"),
        (lambda d: d["equivalences"][0].update(evidence_ref="research/autre.yaml"), "preuve non vérifiée"),
        (lambda d: d.update(equivalences=[]), "équivalence non déclarée"),
    ],
)
def test_malformed_or_unproven_declarations_are_refused(change: Any, message: str) -> None:
    data = cadrage()
    change(data)
    with pytest.raises(Exception, match=message):
        plan_declarations(data, EquivalenceIndex(()), (), NOW)


def test_a_document_hash_is_recomputed_not_trusted(tmp_path: Path) -> None:
    (tmp_path / "doc.txt").write_text("preuve\n", encoding="utf-8")
    declaration = tmp_path / "d.yaml"
    declaration.write_text(yaml.safe_dump({"declared_by": "LAB_AGENT", "documents": {"doc.txt": "0" * 64}}))
    with pytest.raises(DeclarationError, match="empreinte"):
        read_declarations(declaration, tmp_path)
    declaration.write_text(yaml.safe_dump({"declared_by": "LAB_AGENT", "documents": {"../doc.txt": "0" * 64}}))
    with pytest.raises(DeclarationError, match="introuvable"):
        read_declarations(declaration, tmp_path / "sub")


def test_dry_run_needs_no_database() -> None:
    result = runner.invoke(cli.app, ["lab", "declare", str(CADRAGE), "--dry-run", "--repository", str(REPO)])
    assert result.exit_code == 0, result.output
    assert "US500.cash -> index:SPX" in result.output and result.output.count("exposition") == 2
