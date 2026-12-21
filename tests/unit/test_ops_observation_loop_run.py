"""Boucle d'observation périodique (OBS-CODE), exécutée par PowerShell 5.1 avec un faux lanceur (Windows seulement).

Liste de tests du chantier 5, v5 : C1 à C8, C14 à C18, C23, C24, C26, C27, C32, C34, C36, C37, C39 à C41, plus le
contrat d'écriture (points a et b du 20/12). Aucun terminal, aucun ``uv``, aucun ``traderia api serve`` : les tables
de processus, l'horloge et les fichiers du lanceur sont synthétiques (``SIMULATED``).
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest

from tests.ops_loop_support import (
    D11_LAUNCHER_SHA256,
    FAKE_ROOT,
    REPORT_REFUSED,
    SELF_PID,
    WINDOWS,
    Bench,
    Outcome,
    api_serve_processes,
    h_obs_1_form,
    h_obs_1_sha256,
    issue_finished,
    issue_interrupted,
    issue_refused,
    own_line,
    process,
    record,
)

pytestmark = [pytest.mark.unit, WINDOWS]

VALID_SETTING = '{"lever_regle_d11_pour_api": true}'
FIRST = "obs-a-20261221T090100Z"  # début du passage 09:00:00, debut_utc 09:01:00.7, tronqué à la seconde
SECOND = "obs-a-20261221T130100Z"  # période de 240 minutes
FIRST_PASS = "obs-a-20261221T090000Z"  # début du passage selon la boucle


def snapshot(folder: Path) -> dict[str, tuple[str, int]]:
    """Octets et date de chaque fichier, sous-dossiers compris."""
    return {
        str(path.relative_to(folder)): (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def launches(result: dict[str, Any]) -> list[str]:
    return [line for line in result["journal"] if line.startswith("lancer ")]


# --- démarrage normal et bornes (C4, C5, C6) ------------------------------------------------------------------------


def test_a_conforming_launch_runs_its_bounded_passes(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    result = bench.run()
    assert (result["code"], result["motif"], result["invocations"], result["prouves"]) == (0, "BORNE_DE_DUREE", 2, 2)
    assert bench.final_names() == [f"{FIRST}.issue.json", f"{FIRST}.json", f"{SECOND}.issue.json", f"{SECOND}.json"]


@pytest.mark.parametrize("period", ["14", "241", "abc", "", "30.5", "-30", "0x1e"])
def test_a_period_outside_15_to_240_minutes_is_refused_at_start(tmp_path: Path, period: str) -> None:
    result = Bench(tmp_path, period=period).run()
    assert (result["code"], result["motif"], result["invocations"]) == (2, "PARAMETRE_INVALIDE", 0)


@pytest.mark.parametrize(("period", "passes"), [("15", 32), ("30", 16), ("240", 2)])
def test_a_session_is_bounded_to_8_hours(tmp_path: Path, period: str, passes: int) -> None:
    result = Bench(tmp_path, period=period).run()
    assert (result["code"], result["motif"], result["invocations"]) == (0, "BORNE_DE_DUREE", passes)


def test_passes_never_overlap_and_the_period_runs_from_one_start_to_the_next(tmp_path: Path) -> None:
    result = Bench(tmp_path, period="30").run()
    events = [line.split(" ")[0] for line in result["journal"] if line.split(" ")[0] in {"lancer", "attente-sortie"}]
    assert events == ["lancer", "attente-sortie"] * 16  # chaque passage attend la sortie du précédent
    waits = [line for line in result["journal"] if line.startswith("attendre ")]
    assert waits == ["attendre 1675"] * 15  # 1 800 s de période moins les 125 s du passage
    assert all(line == "attente-sortie 240000" for line in result["journal"] if line.startswith("attente-sortie"))


CONSOLE = '"C:\\WINDOWS\\System32\\WindowsPowerShell\\v1.0\\powershell.exe"'


# --- lancement conforme (C40) ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        None,
        CONSOLE,  # console déjà ouverte : .\observation-loop.ps1
        CONSOLE + ' -NoProfile -Command ". .\\observation-loop.ps1"',
        CONSOLE + " -NoProfile -EncodedCommand ZQBjAGgAbwA=",
        own_line().replace("observation-loop.ps1", "autre-script.ps1"),
        own_line().replace("-NoProfile ", ""),
        own_line(extra=" -Inconnu x"),
        own_line(extra=' -Dossier "E:\\Autre"'),
        own_line().replace("powershell.exe", "pwsh.exe"),
        own_line().replace('-Dossier "D:\\Observation"', '-Dossier "D:\\Obs\\"rapport"'),
    ],
)
def test_a_non_conforming_launch_is_refused_first(tmp_path: Path, line: str | None) -> None:
    # Réglage invalide et constat absent : seul le motif du lancement non conforme sort, avant toute autre lecture.
    bench = Bench(tmp_path, own=line, setting="1", record=None)
    before = snapshot(tmp_path / "Observation")
    result = bench.run()
    assert (result["code"], result["motif"], result["invocations"]) == (2, "LANCEMENT_NON_CONFORME", 0)
    assert result["journal"] == ["ligne"]  # ni table des processus, ni horloge, ni lancement avant ce contrôle
    assert snapshot(tmp_path / "Observation") == before


def test_a_dot_sourced_loop_is_refused(tmp_path: Path) -> None:
    result = Bench(tmp_path, invocation=".").run()
    assert (result["code"], result["motif"], result["invocations"]) == (2, "LANCEMENT_NON_CONFORME", 0)


def test_the_optional_period_is_part_of_the_conforming_form(tmp_path: Path) -> None:
    result = Bench(tmp_path, own=own_line(extra=" -PeriodeMinutes 240")).run()
    assert (result["code"], result["invocations"]) == (0, 2)


# --- empreinte du lanceur (C8, C36) ---------------------------------------------------------------------------------


@pytest.mark.parametrize("expected", [D11_LAUNCHER_SHA256, "0" * 64, ""])
def test_another_launcher_fingerprint_refuses_to_start(tmp_path: Path, expected: str) -> None:
    result = Bench(tmp_path, expected_launcher_sha=expected or "absente").run()
    assert (result["code"], result["motif"], result["invocations"]) == (2, "EMPREINTE_LANCEUR", 0)


def test_the_launcher_fingerprint_is_checked_before_each_pass(tmp_path: Path) -> None:
    result = Bench(tmp_path, outcomes=[Outcome(tamper=True)]).run()
    assert (result["code"], result["motif"], result["invocations"]) == (3, "EMPREINTE_LANCEUR", 1)


# --- PowerShell 7 en tête de PSModulePath (job windows-latest de la CI, console pwsh) -------------------------------

# Manifeste à la manière de PowerShell 7 : édition Core, cmdlets exportées par une DLL absente. PowerShell 5.1 qui
# hérite de ce chemin ne peut plus charger automatiquement le module Utility ; ses fonctions de script (Get-FileHash)
# deviennent introuvables, ses cmdlets binaires déjà présentes (ConvertFrom-Json, Write-Host) restent disponibles.
PS7_UTILITY_MANIFEST = """@{
GUID = '1DA87E53-152B-403E-98DC-74D7B4D63D59'
ModuleVersion = '7.0.0.0'
CompatiblePSEditions = @('Core')
PowerShellVersion = '3.0'
CmdletsToExport = @('ConvertFrom-Json', 'Get-FileHash', 'New-Object', 'Set-Variable', 'Start-Sleep', 'Write-Host')
FunctionsToExport = @()
NestedModules = 'Microsoft.PowerShell.Commands.Utility.dll'
}
"""


@pytest.fixture
def ps7_module_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Un dossier de modules à la manière de PowerShell 7 placé en tête de PSModulePath, hérité par powershell.exe."""
    modules = tmp_path / "ps7-modules"
    utility = modules / "Microsoft.PowerShell.Utility"
    utility.mkdir(parents=True)
    (utility / "Microsoft.PowerShell.Utility.psd1").write_text(PS7_UTILITY_MANIFEST, encoding="utf-8-sig")
    # os.environ de Windows ignore la casse : PSMODULEPATH est la variable PSModulePath héritée par powershell.exe
    monkeypatch.setenv("PSMODULEPATH", str(modules) + os.pathsep + os.environ.get("PSMODULEPATH", ""))


@pytest.mark.usefixtures("ps7_module_path")
def test_a_conforming_launch_runs_with_powershell_7_modules_first(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    result = bench.run()
    assert (result["code"], result["motif"], result["invocations"], result["prouves"]) == (0, "BORNE_DE_DUREE", 2, 2)
    assert bench.final_names() == [f"{FIRST}.issue.json", f"{FIRST}.json", f"{SECOND}.issue.json", f"{SECOND}.json"]


@pytest.mark.usefixtures("ps7_module_path")
@pytest.mark.parametrize("expected", [D11_LAUNCHER_SHA256, "0" * 64, ""])
def test_another_launcher_fingerprint_refuses_with_powershell_7_modules_first(tmp_path: Path, expected: str) -> None:
    result = Bench(tmp_path, expected_launcher_sha=expected or "absente").run()
    assert (result["code"], result["motif"], result["invocations"]) == (2, "EMPREINTE_LANCEUR", 0)


@pytest.mark.usefixtures("ps7_module_path")
def test_the_launcher_fingerprint_is_checked_before_each_pass_with_powershell_7_modules_first(tmp_path: Path) -> None:
    result = Bench(tmp_path, outcomes=[Outcome(tamper=True)]).run()
    assert (result["code"], result["motif"], result["invocations"]) == (3, "EMPREINTE_LANCEUR", 1)


@pytest.mark.parametrize("ps7_first", [False, True])
def test_a_missing_launcher_refuses_to_start(tmp_path: Path, request: pytest.FixtureRequest, ps7_first: bool) -> None:
    if ps7_first:
        request.getfixturevalue("ps7_module_path")
    bench = Bench(tmp_path, expected_launcher_sha="0" * 64)
    bench.launcher.unlink()  # empreinte absente : refus, jamais une exception
    result = bench.run()
    assert (result["code"], result["motif"], result["invocations"]) == (2, "EMPREINTE_LANCEUR", 0)


# --- constat H-OBS-1 (C37) ------------------------------------------------------------------------------------------


def _other_form() -> list[dict[str, str]]:
    form = h_obs_1_form()
    form[0] = form[0] | {"ligne": form[0]["ligne"] + " --host 0.0.0.0"}
    return form


RECORD_CASES = [
    (None, "H_OBS_1_ABSENT"),
    ("", "H_OBS_1_ILLISIBLE"),
    ("{", "H_OBS_1_ILLISIBLE"),
    ("[]", "H_OBS_1_ILLISIBLE"),
    ("null", "H_OBS_1_ILLISIBLE"),
    (record(remarque="x"), "H_OBS_1_ILLISIBLE"),
    (record(hypothese="H-OBS-2"), "H_OBS_1_ILLISIBLE"),
    (record(forme_sha256=None), "H_OBS_1_ILLISIBLE"),
    (record().replace('"statut"', '"statut": "vérifiée", "statut"', 1), "H_OBS_1_ILLISIBLE"),  # clé en double
    (record(statut="non vérifiée"), "H_OBS_1_NON_VERIFIEE"),
    (record(statut="Vérifiée"), "H_OBS_1_NON_VERIFIEE"),
    (record(forme=_other_form(), forme_sha256=h_obs_1_sha256(_other_form())), "H_OBS_1_FORME"),
    (record(forme=h_obs_1_form()[:1], forme_sha256=h_obs_1_sha256(h_obs_1_form()[:1])), "H_OBS_1_FORME"),
    (record(forme_sha256="0" * 64), "H_OBS_1_EMPREINTE"),
]


@pytest.mark.parametrize(("content", "motive"), RECORD_CASES)
@pytest.mark.parametrize("setting", [None, VALID_SETTING])
def test_the_h_obs_1_record_is_required_in_every_mode(
    tmp_path: Path, content: str | None, motive: str, setting: str | None
) -> None:
    bench = Bench(tmp_path, record=content, setting=setting)
    result = bench.run()
    assert (result["code"], result["motif"], result["invocations"]) == (2, motive, 0)


def test_a_valid_record_written_with_a_byte_order_mark_is_accepted(tmp_path: Path) -> None:
    bench = Bench(tmp_path, record=None)
    bench.record_path.write_text(record(), encoding="utf-8-sig")
    assert bench.run()["code"] == 0


def test_the_loop_never_writes_the_record(tmp_path: Path) -> None:
    bench = Bench(tmp_path, setting=VALID_SETTING)
    bench.run()
    before = snapshot(bench.config)
    bench.run()  # la seconde exécution trouve les mêmes fichiers, inchangés
    assert snapshot(bench.config) == before


# --- réglage de levée (C14 à C18, C32) ------------------------------------------------------------------------------


def test_an_api_process_without_the_setting_refuses_to_start(tmp_path: Path) -> None:
    result = Bench(tmp_path, tables=[api_serve_processes()]).run()
    assert (result["code"], result["motif"], result["invocations"]) == (2, "LEVEE_ABSENTE", 0)


@pytest.mark.parametrize(
    "content",
    [
        "",
        "   ",
        "null",
        "1",
        "true",
        "[true]",
        '{"lever_regle_d11_pour_api": ""}',
        '{"lever_regle_d11_pour_api": null}',
        '{"lever_regle_d11_pour_api": "oui"}',
        '{"lever_regle_d11_pour_api": 1}',
        '{"lever_regle_d11_pour_api": "true"}',
        '{"lever_regle_d11_pour_api": [true]}',
        '{"lever_regle_d11_pour_api": false}',
        '{"lever_regle_d11_pour_api": True}',
        '{"lever_regle_d11_pour_ap": true}',
        '{"lever_regle_d11_pour_api": true, "autre": 1}',
        '{"lever_regle_d11_pour_api": false, "lever_regle_d11_pour_api": true}',
        '{"Lever_regle_d11_pour_api": true}',
    ],
)
def test_an_invalid_setting_is_refused_at_start(tmp_path: Path, content: str) -> None:
    result = Bench(tmp_path, setting=content, tables=[api_serve_processes()]).run()
    assert (result["code"], result["motif"], result["invocations"]) == (2, "REGLAGE_INVALIDE", 0)


def test_an_unreadable_setting_is_refused_at_start(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    bench.setting_path.mkdir()  # un dossier à la place du fichier : illisible
    result = bench.run()
    assert (result["code"], result["motif"], result["invocations"]) == (2, "REGLAGE_INVALIDE", 0)


def test_the_option_is_passed_only_with_a_valid_setting(tmp_path: Path) -> None:
    without = Bench(tmp_path / "sans").run()
    with_setting = Bench(tmp_path / "avec", setting=VALID_SETTING, tables=[api_serve_processes()]).run()
    plain = launches(without)[0].removeprefix("lancer ").split(" | ")
    lifted = launches(with_setting)[0].removeprefix("lancer ").split(" | ")
    assert plain[0::2] == ["-Accounts", "-Compliance", "-Rapport"]
    assert plain[:4] == ["-Accounts", "config\\demo\\accounts.yaml", "-Compliance", "config\\compliance.yaml"]
    assert plain[5].endswith(f"\\Observation\\en-cours\\{FIRST_PASS}.json")
    assert lifted == [*plain[:5], lifted[5], "-TolererApiServe"]  # seule l'option s'ajoute aux arguments de D11
    assert "-TolererApiServe" not in " ".join(plain)


def test_only_the_api_serve_line_is_tolerated(tmp_path: Path) -> None:
    result = Bench(tmp_path, setting=VALID_SETTING, tables=[api_serve_processes()]).run()
    assert (result["code"], result["invocations"]) == (0, 2)


def test_the_loop_never_writes_the_setting(tmp_path: Path) -> None:
    bench = Bench(tmp_path, setting=VALID_SETTING)
    bench._write_inputs()
    before = snapshot(bench.config)
    bench.run()
    assert snapshot(bench.config) == before


# --- condition 2 de K1 : neuf cas, motif nommé, côté boucle (C34) ---------------------------------------------------

_API = api_serve_processes()
_VENV, _BASE = _API
_UNDER = f"{FAKE_ROOT}\\.venv\\Scripts\\python.exe"


def _with(line: str, which: int = 0) -> list[dict[str, Any]]:
    table = [dict(p) for p in _API]
    table[which]["CommandLine"] = line
    return table


C34_CASES = [
    ("argument_en_plus", _with(_VENV["CommandLine"] + " --host 0.0.0.0"), "API_NON_CONFORME"),
    ("argument_en_moins", _with(_VENV["CommandLine"].removesuffix(" serve")), "AUTRE_PROCESSUS_PYTHON"),
    ("autre_sous_commande", _with(_VENV["CommandLine"].replace("api serve", "api check")), "AUTRE_PROCESSUS_PYTHON"),
    ("pytest", [process(5200, "python.exe", f'"{_UNDER}" -m pytest -q', _UNDER)], "AUTRE_PROCESSUS_PYTHON"),
    ("python_m_traderia", _with(f'"{_UNDER}" -m traderia api serve'), "API_NON_CONFORME"),
    ("casse_differente", _with(_VENV["CommandLine"].replace("C:\\Depot", "C:\\depot")), "API_NON_CONFORME"),
    (
        "executable_hors_environnement",
        [_VENV | {"ExecutablePath": "C:\\Autre\\python.exe", "CommandLine": _VENV["CommandLine"]}, _BASE],
        "API_NON_CONFORME",
    ),
    ("ligne_illisible", [_VENV | {"CommandLine": None}, _BASE], "PROCESSUS_ILLISIBLE"),
    ("processus_disparu", [_VENV, _BASE | {"ParentProcessId": 9999}], "API_NON_CONFORME"),
    (
        "second_ensemble",
        [*_API, _VENV | {"ProcessId": 5300}, _BASE | {"ProcessId": 5301, "ParentProcessId": 5300}],
        "API_EN_SURNOMBRE",
    ),
]


@pytest.mark.parametrize(("case", "table", "motive"), C34_CASES, ids=[c[0] for c in C34_CASES])
def test_each_c34_case_has_a_named_motive_and_no_invocation(
    tmp_path: Path, case: str, table: list[dict[str, Any]], motive: str
) -> None:
    del case
    at_start = Bench(tmp_path / "depart", setting=VALID_SETTING, tables=[table]).run()
    assert (at_start["code"], at_start["motif"], at_start["invocations"]) == (2, motive, 0)
    later = Bench(tmp_path / "ensuite", setting=VALID_SETTING, tables=[[], table]).run()
    assert (later["code"], later["motif"], later["invocations"]) == (3, motive, 1)
    for result in (at_start, later):
        console = "\n".join(result["console"])
        assert "api " not in console and "Depot" not in console and "pytest" not in console  # aucune ligne lue


def test_without_the_setting_a_project_python_process_refuses(tmp_path: Path) -> None:
    table = [process(5200, "python.exe", f'"{_UNDER}" -m pytest -q', _UNDER)]
    result = Bench(tmp_path, tables=[table]).run()
    assert (result["code"], result["motif"], result["invocations"]) == (2, "AUTRE_PROCESSUS_PYTHON", 0)


def test_an_unrelated_python_process_is_ignored(tmp_path: Path) -> None:
    table = [process(5200, "python.exe", '"C:\\Outils\\python.exe" outil.py', "C:\\Outils\\python.exe")]
    assert Bench(tmp_path, tables=[table]).run()["code"] == 0


# --- exclusion mutuelle avec D12 (C39 à C41) ------------------------------------------------------------------------

D12_PYTHON = process(5400, "python.exe", f'"{_UNDER}" -m traderia.mt5.d12_launch --accounts x', _UNDER)
D12_UV = process(5401, "uv.exe", "uv run --no-sync python -m traderia.mt5.d12_launch", "C:\\uv\\uv.exe")
D12_WRAPPER = process(
    5402, "powershell.exe", 'powershell.exe -NoProfile -File "C:\\Depot\\ops\\windows\\d12-launch.ps1"'
)
D12_WRAPPER_CORE = process(5403, "pwsh.exe", "pwsh.exe -File C:\\Depot\\ops\\windows\\D12-Launch.ps1")
UNREADABLE_SHELL = process(5404, "powershell.exe", None)


@pytest.mark.parametrize(
    "table",
    [[D12_PYTHON], [D12_UV], [D12_WRAPPER], [D12_WRAPPER_CORE]],
    ids=["module_python", "module_autre_image", "enveloppe", "enveloppe_pwsh"],
)
@pytest.mark.parametrize("setting", [None, VALID_SETTING])
def test_a_d12_process_refuses_start_or_stops(tmp_path: Path, table: list[dict[str, Any]], setting: str | None) -> None:
    at_start = Bench(tmp_path / "depart", setting=setting, tables=[table]).run()
    assert (at_start["code"], at_start["motif"], at_start["invocations"]) == (2, "D12_EN_COURS", 0)
    later = Bench(tmp_path / "ensuite", setting=setting, tables=[[], table]).run()
    assert (later["code"], later["motif"], later["invocations"]) == (3, "D12_EN_COURS", 1)


def test_the_d12_wrapper_or_an_unreadable_powershell_refuses(tmp_path: Path) -> None:
    result = Bench(tmp_path, tables=[[UNREADABLE_SHELL]]).run()
    assert (result["code"], result["motif"], result["invocations"]) == (2, "POWERSHELL_ILLISIBLE", 0)


def test_its_own_process_and_its_launcher_children_are_not_others(tmp_path: Path) -> None:
    own = process(SELF_PID, "powershell.exe", None)  # sa propre ligne, illisible ici, n'est jamais comptée
    child = process(7100, "powershell.exe", "powershell.exe -File observation-launch.ps1", parent=SELF_PID)
    assert Bench(tmp_path, tables=[[own, child]]).run()["code"] == 0


def test_an_unreadable_launcher_child_is_a_doubt(tmp_path: Path) -> None:
    child = process(7100, "powershell.exe", None, parent=SELF_PID)
    result = Bench(tmp_path, tables=[[], [child]]).run()
    assert (result["code"], result["motif"], result["invocations"]) == (3, "LANCEUR_ENFANT_ILLISIBLE", 1)


def test_the_api_alone_with_a_valid_setting_is_not_d12(tmp_path: Path) -> None:
    assert Bench(tmp_path, setting=VALID_SETTING, tables=[api_serve_processes()]).run()["code"] == 0


# --- nommage et contrat d'écriture (C1, C2, C7, point a) ------------------------------------------------------------


def test_the_final_name_is_the_issue_start_truncated(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    bench.run()
    assert f"{FIRST}.json" in bench.final_names() and f"{FIRST}.issue.json" in bench.final_names()
    assert bench.in_progress_names() == [f"{FIRST_PASS}.stderr.txt", "obs-a-20261221T130000Z.stderr.txt"]


def test_a_refusal_is_named_after_the_pass_start(tmp_path: Path) -> None:
    bench = Bench(tmp_path, outcomes=[Outcome(exit=2, issue=issue_refused(), report=None)])
    result = bench.run()
    assert (result["code"], result["motif"], result["invocations"]) == (3, "PASSAGE_REFUSE", 1)
    assert bench.final_names() == [f"{FIRST_PASS}.issue.json"]


def test_the_report_is_published_before_the_issue(tmp_path: Path) -> None:
    result = Bench(tmp_path).run()
    moves = [line for line in result["journal"] if line.startswith("deplacer ")]
    assert moves[:2] == [
        f"deplacer {FIRST_PASS}.json -> {FIRST}.json",
        f"deplacer {FIRST_PASS}.issue.json -> {FIRST}.issue.json",
    ]


def test_nothing_is_published_before_the_launcher_exits(tmp_path: Path) -> None:
    bench = Bench(tmp_path, outcomes=[Outcome(alive=True)])
    result = bench.run()
    assert (result["code"], result["motif"], result["invocations"]) == (3, "LANCEUR_VIVANT", 1)
    assert bench.final_names() == []
    assert bench.in_progress_names() == [f"{FIRST_PASS}.issue.json", f"{FIRST_PASS}.json", f"{FIRST_PASS}.stderr.txt"]


def test_without_an_issue_nothing_is_published(tmp_path: Path) -> None:
    bench = Bench(tmp_path, outcomes=[Outcome(issue=None)])
    result = bench.run()
    assert (result["code"], result["motif"]) == (3, "ISSUE_ABSENTE")
    assert bench.final_names() == []
    assert not any(line.startswith("deplacer ") for line in result["journal"])


def test_a_taken_final_name_stops_and_moves_nothing(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    taken = bench.folder / f"{FIRST}.issue.json"
    taken.write_text("déjà là", encoding="utf-8")
    result = bench.run()
    assert (result["code"], result["motif"], result["invocations"]) == (3, "NOM_FINAL_PRIS", 1)
    assert taken.read_text(encoding="utf-8") == "déjà là"
    assert f"{FIRST_PASS}.json" in bench.in_progress_names() and f"{FIRST_PASS}.issue.json" in bench.in_progress_names()


def test_a_taken_provisional_name_stops_before_any_invocation(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    (bench.in_progress / f"{FIRST_PASS}.stderr.txt").write_text("", encoding="utf-8")
    result = bench.run()
    assert (result["code"], result["motif"], result["invocations"]) == (3, "NOM_PROVISOIRE_PRIS", 0)


@pytest.mark.parametrize(
    "outcome",
    [
        Outcome(),
        Outcome(exit=2, issue=issue_refused(), report=None),
        Outcome(issue='{"issue": "terminé"'),
        Outcome(report='{"result": "observé", "balance": 98765.43}'),
        Outcome(alive=True),
    ],
    ids=["prouve", "refuse", "issue_illisible", "montant", "vivant"],
)
def test_only_its_own_publications_are_moved(tmp_path: Path, outcome: Outcome) -> None:
    bench = Bench(tmp_path, outcomes=[outcome])
    foreign = {
        bench.in_progress / "obs-a-20201010T000000Z.json": "autre passage",
        bench.in_progress / "obs-a-20201010T000000Z.stderr.txt": "",
        bench.in_progress / "note.txt": "note",
        bench.folder / "obs-a-20201010T000000Z.json": "ancien",
        bench.folder / "a-lire.txt": "texte",
        bench.folder / "archives" / "obs-a-20191010T000000Z.json": "archivé",
    }
    for path, text in foreign.items():
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")
    before = {str(p): v for p, v in ((p, snapshot(p.parent).get(p.name)) for p in foreign)}
    bench.run()
    after = {str(p): snapshot(p.parent).get(p.name) for p in foreign}
    assert after == before


def test_a_failed_second_move_stops_and_leaves_a_report_without_proof(tmp_path: Path) -> None:
    bench = Bench(tmp_path, fail_move_at=2)
    result = bench.run()
    assert (result["code"], result["motif"], result["invocations"]) == (3, "DEPLACEMENT_ECHOUE", 1)
    assert bench.final_names() == [f"{FIRST}.json"]
    assert f"{FIRST_PASS}.issue.json" in bench.in_progress_names()


def test_a_failed_first_move_publishes_nothing(tmp_path: Path) -> None:
    bench = Bench(tmp_path, fail_move_at=1)
    result = bench.run()
    assert (result["code"], result["motif"]) == (3, "DEPLACEMENT_ECHOUE")
    assert bench.final_names() == []


@pytest.mark.parametrize("which", ["folder", "in_progress"])
def test_a_reparse_point_folder_is_refused_at_start(tmp_path: Path, which: str) -> None:
    result = Bench(tmp_path, junction=which).run()
    assert (result["code"], result["motif"], result["invocations"]) == (2, "DOSSIER_LIEN", 0)


def test_a_missing_in_progress_folder_is_refused_at_start(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    bench.in_progress.rmdir()
    result = bench.run()
    assert (result["code"], result["motif"], result["invocations"]) == (2, "DOSSIER_INVALIDE", 0)


def test_a_final_folder_near_the_reader_limit_is_refused_at_start(tmp_path: Path) -> None:
    bench = Bench(tmp_path, period="15")  # 32 passages possibles, 64 fichiers
    for rank in range(5000 - 64):  # avec en-cours : 4 937 entrées ; plus 64 fichiers, une de trop
        (bench.folder / f"f{rank}.txt").write_bytes(b"")
    result = bench.run()
    assert (result["code"], result["motif"], result["invocations"]) == (2, "DOSSIER_PLEIN", 0)


def test_a_final_folder_just_under_the_limit_is_accepted(tmp_path: Path) -> None:
    bench = Bench(tmp_path, period="15")
    for rank in range(5000 - 64 - 1):  # 4 936 entrées : 5 000 au plus en fin de session
        (bench.folder / f"f{rank}.txt").write_bytes(b"")
    assert bench.run()["code"] == 0


# --- arrêt définitif (C3, C23, C24) ---------------------------------------------------------------------------------

UNPROVEN = [
    ("interrompu", Outcome(exit=1, issue=issue_interrupted(), report="{}"), "PASSAGE_INTERROMPU"),
    ("refuse", Outcome(exit=2, issue=issue_refused(), report=None), "PASSAGE_REFUSE"),
    ("code_non_nul", Outcome(issue=issue_finished(code=1), report=REPORT_REFUSED), "PASSAGE_NON_PROUVE"),
    ("rapport_refus", Outcome(report=REPORT_REFUSED), "PASSAGE_NON_PROUVE"),
    ("rapport_absent", Outcome(report=None), "PASSAGE_NON_PROUVE"),
    ("rapport_illisible", Outcome(report="{"), "PASSAGE_NON_PROUVE"),
    ("rapport_vide", Outcome(report=""), "PASSAGE_NON_PROUVE"),
]


@pytest.mark.parametrize(("case", "outcome", "motive"), UNPROVEN, ids=[c[0] for c in UNPROVEN])
def test_each_unproven_pass_stops_for_good(tmp_path: Path, case: str, outcome: Outcome, motive: str) -> None:
    del case
    result = Bench(tmp_path, period="30", outcomes=[outcome, Outcome()]).run()
    assert (result["code"], result["motif"], result["invocations"], result["prouves"]) == (3, motive, 1, 0)
    assert not any(line.startswith("attendre ") for line in result["journal"])  # aucune attente, aucune relance


DOUBTS = [
    ("code_incoherent", {"outcomes": [Outcome(exit=1)]}, "CODE_INCOHERENT"),
    ("code_incoherent_refus", {"outcomes": [Outcome(exit=0, issue=issue_refused(), report=None)]}, "CODE_INCOHERENT"),
    ("vivant", {"outcomes": [Outcome(alive=True)]}, "LANCEUR_VIVANT"),
    ("deplacement", {"fail_move_at": 1}, "DEPLACEMENT_ECHOUE"),
    ("empreinte", {"outcomes": [Outcome(tamper=True)]}, "EMPREINTE_LANCEUR"),
    ("horloge", {"clock_back": True}, "HORLOGE_RECULE"),
    ("exception", {"tables": [[], ["throw"]]}, "EXCEPTION_BOUCLE"),
    (
        "fin_en_recul",
        {
            "outcomes": [
                Outcome(),
                Outcome(start="2026-12-21T08:00:00.0000000Z", end="2026-12-21T08:02:00.0000000Z"),
            ]
        },
        "FIN_RECULE",
    ),
]


@pytest.mark.parametrize(("case", "options", "motive"), DOUBTS, ids=[c[0] for c in DOUBTS])
def test_a_doubt_stops_for_good(tmp_path: Path, case: str, options: dict[str, Any], motive: str) -> None:
    del case
    result = Bench(tmp_path, **options).run()
    assert (result["code"], result["motif"]) == (3, motive)
    assert result["invocations"] <= 2
    assert len(launches(result)) == result["invocations"]


def _issue(**over: Any) -> str:
    data = json.loads(issue_finished())
    data.update(over)
    return json.dumps(data, ensure_ascii=False)


INVALID_ISSUES = [
    ("code_booleen", _issue(code_sortie=True)),
    ("code_texte", _issue(code_sortie="0")),
    ("code_decimal", _issue(code_sortie=0.0)),
    ("code_nan", _issue(code_sortie=0).replace('"code_sortie": 0', '"code_sortie": NaN')),
    ("cle_en_double", _issue().replace('"code_sortie": 0', '"code_sortie": 1, "code_sortie": 0')),
    ("cle_en_trop", _issue(motif="x")),
    ("cle_absente", json.dumps({k: v for k, v in json.loads(issue_finished()).items() if k != "delai_s"})),
    ("issue_inconnue", _issue(issue="fini")),
    ("heure_sans_fuseau", _issue(debut_utc="2026-12-21T09:01:00")),
    ("heure_texte", _issue(debut_utc="lundi")),
    ("fin_avant_debut", _issue(fin_utc="2026-12-21T08:00:00.0000000Z")),
    ("racine_liste", "[]"),
    ("vide", ""),
    ("trop_grande", _issue(debut_attente_utc="x" * 70_000)),
]


@pytest.mark.parametrize(("case", "text"), INVALID_ISSUES, ids=[c[0] for c in INVALID_ISSUES])
def test_invalid_json_types_are_a_doubt(tmp_path: Path, case: str, text: str) -> None:
    del case
    bench = Bench(tmp_path, outcomes=[Outcome(issue=text)])
    result = bench.run()
    assert (result["code"], result["motif"], result["invocations"]) == (3, "ISSUE_ILLISIBLE", 1)
    assert bench.final_names() == [f"{FIRST_PASS}.issue.json", f"{FIRST_PASS}.json"]  # nom du début de la boucle


def test_no_pass_follows_a_stop(tmp_path: Path) -> None:
    bench = Bench(tmp_path, period="30", outcomes=[Outcome(exit=2, issue=issue_refused(), report=None)])
    result = bench.run()
    assert (result["invocations"], len(launches(result))) == (1, 1)
    assert not any(line.startswith("attendre ") for line in result["journal"])
    files = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*") if p.is_file())
    assert not [f for f in files if "Observation" in f and "obs-a-" not in f]  # aucun fichier d'état ni de reprise


# --- aucun montant (C27) --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("key", ["balance", "equity", "margin", "profit"])
def test_a_report_with_an_amount_is_never_published(tmp_path: Path, key: str) -> None:
    report = json.dumps({"result": "observé", "data_origin": "SIMULATED", "faits": {key: 98765.43}})
    bench = Bench(tmp_path, outcomes=[Outcome(report=report)])
    result = bench.run()
    assert (result["code"], result["motif"]) == (3, "MONTANT_DANS_LE_RAPPORT")
    assert bench.final_names() == []
    assert "98765" not in result["stdout"] and key not in "\n".join(result["console"])
    assert not any("98765" in name for name in os.listdir(bench.folder))


def test_the_console_never_shows_a_path_a_line_or_a_content(tmp_path: Path) -> None:
    bench = Bench(tmp_path, setting=VALID_SETTING, tables=[api_serve_processes()])
    result = bench.run()
    console = "\n".join(result["console"])
    for forbidden in (str(tmp_path), FAKE_ROOT, "api serve", "observé", "SIMULATED", "accounts.yaml"):
        assert forbidden not in console


# --- lancement réel d'un faux lanceur par powershell.exe (C21, C26) -------------------------------------------------

FAKE_LAUNCHER = r"""param([string]$Accounts, [string]$Compliance, [string]$Rapport, [switch]$TolererApiServe)
$journal = Join-Path (Split-Path -Parent $PSCommandPath) 'faux-lanceur.log'
$entree = [DateTime]::UtcNow.ToString('o') + ' debut ' + ($args.Count) + ' ' + $Accounts + ' | ' + $Compliance
$entree += ' | ' + [IO.Path]::GetFileName($Rapport) + ' | ' + $TolererApiServe
[IO.File]::AppendAllText($journal, $entree + "`r`n")
Start-Sleep -Milliseconds 1500
$debut = [DateTime]::UtcNow
$corps = '{"result": "observé", "data_origin": "SIMULATED", "account": "compte de démo A", '
$corps += '"controls": "contrôles 1 à 6 du texte n° 2 satisfaits au rattachement"}'
[IO.File]::WriteAllText($Rapport, $corps)
$issue = [IO.Path]::ChangeExtension($Rapport, '.issue.json')
$d = $debut.ToString('o')
$texte = '{"issue": "terminé", "code_sortie": 0, "debut_utc": "' + $d + '", "fin_utc": "'
$texte += [DateTime]::UtcNow.ToString('o') + '", "delai_s": 120, "attente_prudentielle_s": 60, '
$texte += '"debut_attente_utc": "' + $d + '", "fin_attente_utc": "' + $d + '"}'
[IO.File]::WriteAllText($issue, $texte)
[IO.File]::AppendAllText($journal, [DateTime]::UtcNow.ToString('o') + " fin`r`n")
exit 0
"""


def test_the_only_command_run_is_the_launcher_with_its_arguments(tmp_path: Path) -> None:
    bench = Bench(tmp_path, launcher_text=FAKE_LAUNCHER)
    result = bench.run(real_launch=True)
    assert (result["code"], result["invocations"], result["prouves"]) == (0, 0, 2)  # le faux journal du banc est vide
    log = (tmp_path / "faux-lanceur.log").read_text(encoding="utf-8").splitlines()
    starts = [line for line in log if " debut " in line]
    assert len(starts) == 2
    for line in starts:
        # aucun argument en plus ; chemins des comptes et de la conformité passés tels quels ; pas d'option
        assert " debut 0 config\\demo\\accounts.yaml | config\\compliance.yaml | obs-a-" in line
        assert line.endswith("| False")


def test_the_next_pass_starts_after_the_previous_process_exits(tmp_path: Path) -> None:
    bench = Bench(tmp_path, launcher_text=FAKE_LAUNCHER)
    bench.run(real_launch=True)
    log = (tmp_path / "faux-lanceur.log").read_text(encoding="utf-8").splitlines()
    kinds = [line.split(" ")[1] for line in log]
    assert kinds == ["debut", "fin", "debut", "fin"]  # aucun chevauchement : N+1 commence après la fin de N
    assert log[1].split(" ")[0] < log[2].split(" ")[0]


# --- aucun nom d'utilisateur ni chemin de profil dans le constat (condition de Principal, 20/12) --------------------

FICTITIOUS_USER = "Utilisateur-Fictif"
PROFILE_PYTHON = f"C:\\Users\\{FICTITIOUS_USER}\\AppData\\Roaming\\uv\\python\\cpython-3.13\\python.exe"


def test_a_profile_path_never_enters_the_record() -> None:
    table = api_serve_processes(base=PROFILE_PYTHON)
    assert FICTITIOUS_USER in table[1]["CommandLine"]  # la ligne observée porte bien le profil
    form = h_obs_1_form()
    hashed = "\n".join("\t".join(e[k] for k in ("role", "image", "executable", "parent", "ligne")) for e in form)
    assert hashlib.sha256(hashed.encode("utf-8")).hexdigest() == h_obs_1_sha256()
    for text in (json.dumps(form, ensure_ascii=False), hashed, record()):
        assert FICTITIOUS_USER not in text and "\\Users\\" not in text


def test_the_profile_python_is_tolerated_through_the_hors_racine_template(tmp_path: Path) -> None:
    result = Bench(tmp_path, setting=VALID_SETTING, tables=[api_serve_processes(base=PROFILE_PYTHON)]).run()
    assert (result["code"], result["invocations"]) == (0, 2)
    assert FICTITIOUS_USER not in "\n".join(result["console"])


def test_a_record_copied_from_a_real_line_is_refused(tmp_path: Path) -> None:
    form = h_obs_1_form()
    form[1] = form[1] | {"executable": PROFILE_PYTHON}  # un chemin de profil recopié au lieu du gabarit
    content = record(forme=form, forme_sha256=h_obs_1_sha256(form))
    result = Bench(tmp_path, record=content, setting=VALID_SETTING).run()
    assert (result["code"], result["motif"], result["invocations"]) == (2, "H_OBS_1_FORME", 0)
    assert FICTITIOUS_USER not in result["stdout"]


# --- traçabilité de la levée (remarque R-a du chantier 5) -----------------------------------------------------------


@pytest.mark.parametrize(("setting", "word"), [(None, "non"), (VALID_SETTING, "oui")])
def test_the_console_says_whether_the_lift_is_active(tmp_path: Path, setting: str | None, word: str) -> None:
    result = Bench(tmp_path, setting=setting).run()
    assert f"levée de la règle D11 pour l'API : {word}" in "\n".join(result["console"])
