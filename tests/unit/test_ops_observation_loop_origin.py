"""Rapports publiés par la boucle (corrections avant lancement, point e) : provenance, compte et contrôles.

La boucle reçoit la provenance attendue des rapports en paramètre obligatoire (``-ProvenanceAttendue``), sans valeur
par défaut : ``XM_DEMO`` ou ``SIMULATED``, à l'octet près, sinon refus au démarrage avant toute lecture. Le point
d'entrée ``observation-loop.ps1`` passe le seul littéral de la provenance XM, sans l'exposer en ligne de commande.
Un passage n'est prouvé que si son rapport porte cette provenance, le compte de démo A et la phrase des contrôles du
rattachement. Le banc attend ``SIMULATED`` : aucun passage du banc ne se présente comme une mesure XM.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from tests.ops_loop_support import LOOP_MODULE, LOOP_SCRIPT, REPORT_OBSERVED, ROOT, WINDOWS, Bench, Outcome
from traderia.api.observation_report import OBSERVED_CONTROLS
from traderia.api.schemas import ACCOUNT_A_LABEL
from traderia.core.contracts import DataOrigin

pytestmark = pytest.mark.unit

ACCOUNT = ACCOUNT_A_LABEL
CONTROLS = OBSERVED_CONTROLS
PRODUCER = ROOT / "src" / "traderia" / "mt5" / "observation_launch.py"


def _report(**changes: Any) -> str:
    content: dict[str, Any] = json.loads(REPORT_OBSERVED)
    for key, value in changes.items():
        if value is ...:
            del content[key]
        else:
            content[key] = value
    return json.dumps(content, ensure_ascii=True, indent=2)


def test_the_bench_report_names_the_account_and_the_controls() -> None:
    content = json.loads(REPORT_OBSERVED)
    assert (content["data_origin"], content["account"], content["controls"]) == ("SIMULATED", ACCOUNT, CONTROLS)


@WINDOWS
@pytest.mark.parametrize(
    "origin",
    [None, "", "simulated", "SIMULATED ", "EXTERNAL_HISTORICAL", "xm_demo"],
    ids=["absente", "vide", "casse", "espace", "externe", "casse_xm"],
)
def test_a_missing_or_unknown_expected_origin_refuses_before_any_reading(tmp_path: Path, origin: str | None) -> None:
    result = Bench(tmp_path, expected_origin=origin).run()
    assert (result["code"], result["motif"], result["invocations"]) == (2, "PARAMETRE_INVALIDE", 0)
    assert result["journal"] == []  # ni ligne de commande, ni table, ni attente


@WINDOWS
@pytest.mark.parametrize(
    "report",
    [
        _report(data_origin="EXTERNAL_HISTORICAL"),
        _report(data_origin=None),
        _report(data_origin=...),
        _report(data_origin="simulated"),
        _report(account="compte de démo B"),
        _report(account=...),
        _report(controls="contrôles satisfaits"),
        _report(controls=...),
    ],
    ids=[
        "autre_provenance",
        "provenance_nulle",
        "provenance_absente",
        "provenance_casse",
        "autre_compte",
        "compte_absent",
        "autres_controles",
        "controles_absents",
    ],
)
def test_a_report_without_the_expected_origin_account_or_controls_is_not_proven(tmp_path: Path, report: str) -> None:
    result = Bench(tmp_path, outcomes=[Outcome(report=report)]).run()
    assert (result["code"], result["motif"], result["invocations"], result["prouves"]) == (
        3,
        "PASSAGE_NON_PROUVE",
        1,
        0,
    )


@WINDOWS
def test_the_console_names_the_expected_origin_at_start_and_at_the_end(tmp_path: Path) -> None:
    console = Bench(tmp_path).run()["console"]
    assert "provenance attendue : SIMULATED" in console[0]
    assert "provenance attendue : SIMULATED" in console[-1]


def test_the_entry_point_passes_only_the_xm_origin_and_does_not_expose_it() -> None:
    text = LOOP_SCRIPT.read_text("utf-8-sig")
    passed = re.findall(r"-ProvenanceAttendue '([^']*)'", text)
    assert passed == [DataOrigin.XM_DEMO.value]
    block = text[text.index("param(") : text.index(")\n", text.index("param("))]
    assert "Provenance" not in block  # aucun paramètre du point d'entrée ne la choisit


def _loop_constant(name: str) -> str:
    text = LOOP_MODULE.read_text("utf-8-sig")
    found: list[str] = re.findall(rf"^Set-Variable -Name {name} -Value '([^']*)' -Option Constant$", text, re.MULTILINE)
    assert len(found) == 1, name
    return found[0]


def test_the_loop_the_producer_and_the_interface_share_the_account_and_controls_phrases() -> None:
    # Une phrase changée d'un seul côté ferait refuser tous les passages réels sans qu'aucun test du banc n'échoue.
    assert _loop_constant("OBSERVATION_ACCOUNT_LABEL") == ACCOUNT_A_LABEL
    assert _loop_constant("OBSERVATION_CONTROLS") == OBSERVED_CONTROLS
    producer = PRODUCER.read_text("utf-8")
    assert f'"account": "{ACCOUNT_A_LABEL}",' in producer
    assert f'"controls": "{OBSERVED_CONTROLS}",' in producer
