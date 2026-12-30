"""Sorties sous un mandat signé avant le protocole 2 (ADR 0051, « Conséquences ») : les deux chemins qui jugent une
réduction ou une fermeture, le dernier mandat signé et le registre virtuel, rendent encore ce mandat depuis un registre
déjà écrit. Ils ne passent par aucune vérification canonique ni par le contrôle d'entrée du gardien."""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

import pytest

from tests.factories import NOW, mandate
from tests.unit.test_guardian_protocol_2_old_mandate import old_envelope, write_old_registry
from traderia.control.registry import mandate_registry
from traderia.control_service.mandate_facts import register_mandate
from traderia.core.ports import FixedClock
from traderia.runtime.control_facts import RegisterFactsReader

pytestmark = pytest.mark.unit


class NoCommands:
    def command_owners(self, account_ref: str) -> dict[UUID, str]:
        return {}


def test_the_facts_of_an_exit_still_carry_the_mandate_signed_before_the_change(tmp_path: Path) -> None:
    path = tmp_path / "mandates.jsonl"
    write_old_registry(path, old_envelope(mandate()))
    reader = RegisterFactsReader(mandates=mandate_registry(path), owners=NoCommands(), clock=FixedClock(NOW))
    facts = reader.register_facts("xm-demo-a", frozenset({"EURUSD"}))
    assert facts.mandate is not None and facts.mandate.mandate_id == "m1-demo"
    assert facts.mandate.guardian.qualified_ea_version is None  # aucune entrée possible, les sorties continuent
    assert not facts.mandate_expired


def test_the_virtual_register_still_finds_the_mandate_signed_before_the_change(tmp_path: Path) -> None:
    path = tmp_path / "mandates.jsonl"
    write_old_registry(path, old_envelope(mandate()))
    found = register_mandate(mandate_registry(path), "m1-demo", NOW)
    assert found is not None
