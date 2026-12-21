"""Lanceur à paliers : option ``-TolererApiServe`` (décision K1, voie 1 ; conditions 1, 2 et 4 du propriétaire).

C33 : sans l'option, la détection est exactement celle de D11 (copie du lanceur exécuté pour D11, empreinte vérifiée).
C34 : avec l'option, seule la forme exacte H-OBS-1 de ``traderia api serve`` est tolérée ; le filtre du lanceur et le
contrôle préalable de la boucle décident pareil sur les mêmes tables (condition du chantier 5). C36 : le diff du
lanceur se limite à l'option, au bloc partagé et aux deux lignes qui l'appellent.

Tables synthétiques seulement : une fonction ``Get-CimInstance`` définie avant la fonction extraite prime sur
l'applet de commande ; aucun processus réel n'est lancé.
"""

from __future__ import annotations

import difflib
import json
from pathlib import Path
from typing import Any

import pytest

from tests.ops_loop_support import (
    D11_LAUNCHER,
    FAKE_ROOT,
    LAUNCHER,
    LOOP_MODULE,
    SELF_PID,
    WINDOWS,
    api_serve_processes,
    process,
    ps_quote,
    run_powershell,
)

pytestmark = pytest.mark.unit

CHECK = "Get-ProjectPythonProcesses"
FILTER = "Select-ApiServeNonToleres"
SHARED_START = "# --- H-OBS-1 : début du bloc partagé"
SHARED_END = "# --- H-OBS-1 : fin du bloc partagé ---"

_API = api_serve_processes()
_VENV, _BASE = _API
_UNDER = f"{FAKE_ROOT}\\.venv\\Scripts\\python.exe"


def _with(line: str | None, which: int = 0, **over: Any) -> list[dict[str, Any]]:
    table = [dict(p) for p in _API]
    table[which]["CommandLine"] = line
    table[which].update(over)
    return table


# Les tables de C33 (v5) : aucun processus, pytest, api serve exacte, api serve avec un argument, illisible, deux.
C33_TABLES = {
    "aucun": [],
    "pytest": [process(5200, "python.exe", f'"{_UNDER}" -m pytest -q', _UNDER)],
    "api_serve_exacte": _API,
    "api_serve_argument": _with(_VENV["CommandLine"] + " --host 0.0.0.0"),
    "illisible": [process(5201, "python.exe", None, None)],
    "deux": [
        process(5202, "python.exe", f'"{_UNDER}" -m pytest', _UNDER),
        process(5203, "pythonw.exe", '"C:\\Outils\\pythonw.exe" -c "traderia"', "C:\\Outils\\pythonw.exe"),
    ],
}

# Les neuf cas de C34, plus la forme exacte (seule tolérée).
C34_TABLES = {
    "exacte": _API,
    "argument_en_plus": _with(_VENV["CommandLine"] + " --observation x.json"),
    "argument_en_moins": _with(_VENV["CommandLine"].removesuffix(" serve")),
    "autre_sous_commande": _with(_VENV["CommandLine"].replace("api serve", "api check")),
    "pytest": C33_TABLES["pytest"],
    "python_m_traderia": _with(f'"{_UNDER}" -m traderia api serve'),
    "casse_differente": _with(_VENV["CommandLine"].replace("api serve", "API serve")),
    "executable_hors_environnement": _with(_VENV["CommandLine"], ExecutablePath="C:\\Autre\\python.exe"),
    "ligne_illisible": _with(None),
    "processus_disparu": [_VENV, _BASE | {"ParentProcessId": 9999}],
    "second_ensemble": [*_API, _VENV | {"ProcessId": 5300}, _BASE | {"ProcessId": 5301, "ParentProcessId": 5300}],
}


# Remarque A1 du chantier 5 : « agree » sur l'union des tables distinctes de C33 et de C34 (table vide, processus
# illisible, pythonw hors racine qui nomme traderia : les cas où les deux côtés suivent des chemins différents).
AGREE_TABLES = C34_TABLES | {f"c33_{k}": v for k, v in C33_TABLES.items() if v not in C34_TABLES.values()}


def _functions(path: Path, *names: str) -> str:
    """Extrait par l'AST les fonctions nommées du script ; rien d'autre du script ne s'exécute."""
    finds = "; ".join(
        f"$f = $ast.Find({{ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] "
        f"-and $n.Name -eq '{name}' }}, $true); $code += $f.Extent.Text + \"`n\""
        for name in names
    )
    return (
        "$t = $null; $e = $null; $code = ''; "
        f"$ast = [System.Management.Automation.Language.Parser]::ParseFile({ps_quote(str(path))}, [ref]$t, [ref]$e); "
        f"{finds}; "
    )


def _shared_block(path: Path) -> str:
    text = path.read_text(encoding="utf-8-sig")
    return text[text.index(SHARED_START) : text.index(SHARED_END) + len(SHARED_END)]


def _table_function(table: list[dict[str, Any]]) -> str:
    rows = json.dumps(table)
    # PowerShell 5.1 : ConvertFrom-Json passe un tableau JSON comme un seul objet ; ForEach-Object le déroule
    unrolled = f"@({ps_quote(rows)} | ConvertFrom-Json | ForEach-Object {{ $_ }})"
    return f"function Get-CimInstance {{ param([string]$ClassName) return {unrolled} }}\n"


def _launcher_decision(path: Path, table: list[dict[str, Any]], tolerate: bool, tmp_path: Path) -> list[int]:
    """Processus que le lanceur retiendrait pour refuser : détection D4-bis, puis le filtre sous l'option."""
    script = (
        "$ErrorActionPreference = 'Stop'\nSet-StrictMode -Version Latest\n"
        + _table_function(table)
        + _functions(path, CHECK)
        + f"\n$Racine = {ps_quote(FAKE_ROOT)}\n. ([scriptblock]::Create($code))\n"
        + "$autres = @(Get-ProjectPythonProcesses)\n"
    )
    if tolerate:
        script += (
            f"$bloc = {ps_quote(_shared_block(path))}\n. ([scriptblock]::Create($bloc))\n"
            f"$autres = @({FILTER} -processus $autres -racine $Racine)\n"
        )
    script += "'PIDS ' + (@($autres | ForEach-Object { [int]$_.ProcessId }) -join ',')\n"
    done = run_powershell(script, tmp_path)
    assert done.returncode == 0, done.stderr
    line = next(line for line in done.stdout.splitlines() if line.startswith("PIDS"))
    return [int(p) for p in line.removeprefix("PIDS").split(",") if p.strip()]


def _loop_motive(table: list[dict[str, Any]], lifted: bool, tmp_path: Path) -> str | None:
    script = (
        "$ErrorActionPreference = 'Stop'\nSet-StrictMode -Version Latest\n"
        f"Import-Module {ps_quote(str(LOOP_MODULE))} -Force\n"
        f"$table = @({ps_quote(json.dumps(table))} | ConvertFrom-Json | ForEach-Object {{ $_ }})\n"
        "$motif = & (Get-Module observation-loop) { param($t, $r, $s, $l) "
        "Get-ProcessTableMotive -Table $t -Racine $r -Soi $s -Leve $l } "
        f"$table {ps_quote(FAKE_ROOT)} {SELF_PID} ${str(lifted).lower()}\n"
        "'MOTIF ' + [string]$motif\n"
    )
    done = run_powershell(script, tmp_path)
    assert done.returncode == 0, done.stderr
    line = next(line for line in done.stdout.splitlines() if line.startswith("MOTIF"))
    return line.removeprefix("MOTIF").strip() or None


# --- C33 : sans l'option, la détection est celle de D11 --------------------------------------------------------------


def test_the_detection_functions_are_unchanged_from_d11() -> None:
    old, new = D11_LAUNCHER.read_text(encoding="utf-8-sig"), LAUNCHER.read_text(encoding="utf-8-sig")
    for name in (CHECK, "Write-Refusal", "Write-Issue", "Get-ObservationProcesses", "Format-Utc"):
        start_old, start_new = old.index(f"function {name}"), new.index(f"function {name}")
        body_old = old[start_old : old.index("\n}", start_old)]
        body_new = new[start_new : new.index("\n}", start_new)]
        assert body_old == body_new, name


@WINDOWS
@pytest.mark.parametrize("name", list(C33_TABLES))
def test_without_the_option_the_detection_is_d11s(tmp_path: Path, name: str) -> None:
    table = C33_TABLES[name]
    old = _launcher_decision(D11_LAUNCHER, table, tolerate=False, tmp_path=tmp_path)
    new = _launcher_decision(LAUNCHER, table, tolerate=False, tmp_path=tmp_path)
    assert old == new
    assert (old == []) == (name == "aucun")  # D11 refuse tout processus Python du projet, API comprise


# --- C34 : avec l'option, la forme exacte seulement ------------------------------------------------------------------


@WINDOWS
@pytest.mark.parametrize("name", list(C34_TABLES))
def test_with_the_option_only_the_exact_api_serve_line_is_tolerated(tmp_path: Path, name: str) -> None:
    table = C34_TABLES[name]
    remaining = _launcher_decision(LAUNCHER, table, tolerate=True, tmp_path=tmp_path)
    if name == "exacte":
        assert remaining == []
    else:
        found = _launcher_decision(LAUNCHER, table, tolerate=False, tmp_path=tmp_path)
        assert found and remaining == found  # rien n'est retiré : tout ou rien


@WINDOWS
@pytest.mark.parametrize("lifted", [True, False], ids=["leve", "non_leve"])
@pytest.mark.parametrize("name", list(AGREE_TABLES))
def test_the_launcher_filter_and_the_loop_precheck_agree(tmp_path: Path, name: str, lifted: bool) -> None:
    table = AGREE_TABLES[name]
    launcher_refuses = bool(_launcher_decision(LAUNCHER, table, tolerate=lifted, tmp_path=tmp_path))
    loop_refuses = _loop_motive(table, lifted, tmp_path) is not None
    assert launcher_refuses == loop_refuses


# --- C36 : diff du lanceur limité à quatre éléments ------------------------------------------------------------------


# Exclusion mutuelle des lectures (corrections avant lancement, point b) : deux fonctions neuves, retirées entières
# avant le diff, puis la lecture du parent, trois lignes par vérification et quatre d'en-tête, épinglés ci-dessous
READ_FUNCTIONS = ("Get-OtherReaders", "Write-ReadRefusal")
READ_LINES = [
    "# 1 ter. exclusion mutuelle des lectures, aux deux vérifications : un PowerShell (powershell, pwsh, ISE) autre",
    "#    que lui-même qui nomme d12-launch.ps1, histo-launch.ps1, observation-loop.ps1 ou observation-launch.ps1, ou",
    "#    dont la ligne ne se lit pas, fait refuser de même, motif « LECTURE_EN_COURS » (PID et image seulement), code",
    "#    2 ; le parent n'est toléré que s'il est la boucle ou une console qui ne nomme aucune lecture ;",
    "$parent = [int](Get-CimInstance -ClassName Win32_Process -Filter ('ProcessId = ' + $PID)).ParentProcessId",
]
READ_CALLS = [
    "$tableLecteurs = @(Get-CimInstance -ClassName Win32_Process)",
    "$lecteurs = @(Get-OtherReaders -tous $tableLecteurs -soi $PID -parent $parent)",
]


def _without_read_functions(text: str) -> str:
    for name in READ_FUNCTIONS:
        start = text.index(f"\nfunction {name}(")
        end = text.index("\n}\n", start) + len("\n}\n")
        assert text[end] == "\n"  # une ligne vide suit la fonction : retirée avec elle
        text = text[:start] + text[end:]
        assert f"function {name}(" not in text
    return text


def test_the_launcher_diff_is_limited_to_the_option() -> None:
    old = D11_LAUNCHER.read_text(encoding="utf-8-sig").splitlines()
    new_text = LAUNCHER.read_text(encoding="utf-8-sig")
    new = _without_read_functions(new_text.replace("\r\n", "\n")).splitlines()
    removed = [line for line in difflib.ndiff(old, new) if line.startswith("- ")]
    added = [line[2:] for line in difflib.ndiff(old, new) if line.startswith("+ ")]
    assert removed == ["-     [string]$Rapport"]  # la virgule de la déclaration suivante
    block = set(_shared_block(LAUNCHER).splitlines())
    calls = [line for line in added if FILTER in line and line not in block]  # la définition est dans le bloc
    assert calls == [f"if ($TolererApiServe) {{ $autres = @({FILTER} -processus $autres -racine $Racine) }}"] * 2
    others = [line for line in added if line not in block and line not in calls and line.strip()]
    refusals = [
        f"if ($lecteurs.Count -gt 0) {{ Write-ReadRefusal -verification '{moment}' -processus $lecteurs }}"
        for moment in ("avant_attente", "apres_attente")
    ]
    assert others == [
        *READ_LINES[:4],
        "    [string]$Rapport,",
        "    [switch]$TolererApiServe",
        READ_LINES[4],
        *READ_CALLS,
        refusals[0],
        *READ_CALLS,
        refusals[1],
    ]
    assert new_text.count(f"{FILTER} -processus") == 2


def test_the_filter_runs_only_under_the_option_and_before_each_refusal() -> None:
    code = "\n".join(
        line for line in LAUNCHER.read_text(encoding="utf-8-sig").splitlines() if not line.lstrip().startswith("#")
    )
    first = code.index("$autres = @(Get-ProjectPythonProcesses)")
    filters = [i for i in range(len(code)) if code.startswith(f"if ($TolererApiServe) {{ $autres = @({FILTER}", i)]
    refusals = [i for i in range(len(code)) if code.startswith("if ($autres.Count -gt 0) { Write-Refusal", i)]
    assert len(filters) == 2 and len(refusals) == 2
    assert first < filters[0] < refusals[0] < filters[1] < refusals[1] < code.index("Start-Process")
    assert code.count("Start-Process") == 1  # arguments du lancement inchangés (test de diff ci-dessus)


def test_the_shared_block_is_byte_identical_in_the_launcher_and_the_loop() -> None:
    """Les lignes du bloc H-OBS-1 ne sont vues ni par ``calls`` ni par ``others`` : elles sont épinglées ici, octets."""
    start, end = SHARED_START.encode("utf-8"), SHARED_END.encode("utf-8")
    blocks = []
    for path in (LAUNCHER, LOOP_MODULE):
        raw = path.read_bytes()
        assert raw.count(start) == 1 and raw.count(end) == 1, path
        blocks.append(raw[raw.index(start) : raw.index(end) + len(end)])
    assert blocks[0] == blocks[1]
    assert b"\r\n" in blocks[0] and b"\n" not in blocks[0].replace(b"\r\n", b"")  # CRLF des deux côtés
