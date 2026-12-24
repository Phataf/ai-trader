"""Banc des tests de la boucle d'observation périodique (OBS-CODE) : PowerShell 5.1, faux lanceur, fausse horloge.

Rien ne vise un terminal, ``uv``, ``traderia api serve`` ni MetaTrader5 : la boucle reçoit des fonctions injectées
(ligne de commande propre, table des processus, horloge, attente, lancement, déplacement, console) et un faux lanceur
qui écrit un rapport et une issue synthétiques (``SIMULATED``). Chaque appel lance ``powershell.exe`` une fois.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
WINDOWS_DIR = ROOT / "ops" / "windows"
LOOP_MODULE = WINDOWS_DIR / "observation-loop.psm1"
LOOP_SCRIPT = WINDOWS_DIR / "observation-loop.ps1"
LAUNCHER = WINDOWS_DIR / "observation-launch.ps1"
D11_LAUNCHER = ROOT / "tests" / "fixtures" / "ops" / "observation-launch-d11.ps1"
D11_LAUNCHER_SHA256 = "b1ac0e5c333eec86bd28b5f7687c7da311ae7466165c46dd2ac1b0c1299d4b83"

# Les tests PowerShell tournent réellement sous Windows (job windows-latest de la CI) ; ailleurs, saut déclaré.
POWERSHELL = shutil.which("powershell.exe")
WINDOWS = pytest.mark.skipif(
    sys.platform != "win32" or POWERSHELL is None,
    reason="PowerShell 5.1 de Windows seulement ; sous Linux, seules les preuves statiques tournent (saut déclaré)",
)

SELF_PID = 7000
PARENT_CONSOLE_PID = 6990
START = "2026-12-21T09:00:00.0000000Z"
FAKE_ROOT = "C:\\Depot\\traderia"


# Un PID fictif d'une table synthétique peut être celui que Windows donne au PowerShell du banc : la fonction extraite
# s'écarte elle-même (``-eq $PID``), la ligne fictive disparaît et le banc lit une liste vide. La fausse table le
# détecte et sort avec ce code et cette marque ; seul ce cas est rejoué, avec un nouveau processus.
PID_TAKEN_EXIT = 97
PID_TAKEN_MARK = "PID_FICTIF_DEJA_PRIS"
PID_ATTEMPTS = 5


def fake_cim_instance(rows: str, parameters: str = "$ClassName, $Filter") -> str:
    """Définit ``Get-CimInstance`` sur ``rows`` (expression PowerShell), avec la garde contre le PID du banc."""
    return (
        f"function Get-CimInstance {{ param({parameters}) $lignes = @({rows}); "
        "if (@($lignes | ForEach-Object { [int]$_.ProcessId }) -contains $PID) "
        f"{{ [Console]::Out.WriteLine('{PID_TAKEN_MARK}'); exit {PID_TAKEN_EXIT} }}; return $lignes }}"
    )


def with_a_free_pid(run: Callable[[], subprocess.CompletedProcess[str]]) -> subprocess.CompletedProcess[str]:
    """Lance le banc ; le relance, nouveau processus, seulement si son PowerShell a reçu un PID de la table."""
    for _ in range(PID_ATTEMPTS):
        done = run()
        if done.returncode != PID_TAKEN_EXIT or PID_TAKEN_MARK not in done.stdout:
            return done
    pytest.fail(f"{PID_TAKEN_MARK} : {PID_ATTEMPTS} processus PowerShell de suite ont reçu un PID de la table fictive")


def make_junction(link: Path, target: Path) -> None:
    """Jonction NTFS (point d'analyse), sans droits d'administrateur."""
    done = subprocess.run(  # noqa: S603 - interpréteur de commandes du système, chemins du test
        ["cmd.exe", "/c", "mklink", "/J", str(link), str(target)],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr


def ps_quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_powershell(script: str, tmp_path: Path, timeout: float = 120) -> subprocess.CompletedProcess[str]:
    """Écrit le script (UTF-8 avec BOM, lu correctement par PowerShell 5.1) et l'exécute seul."""
    file = tmp_path / f"bench-{hashlib.sha256(script.encode()).hexdigest()[:12]}.ps1"
    # PowerShell 5.1 écrit dans la page de code OEM de la console : sortie forcée en UTF-8
    file.write_text("[Console]::OutputEncoding = [Text.Encoding]::UTF8\n" + script, encoding="utf-8-sig")
    assert POWERSHELL is not None
    return with_a_free_pid(
        lambda: subprocess.run(  # noqa: S603 - PowerShell du système, script synthétique du test
            [POWERSHELL, "-NoProfile", "-NonInteractive", "-File", str(file)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout,
            check=False,
        )
    )


def process(
    pid: int,
    name: str,
    line: str | None,
    exe: str | None = None,
    parent: int = PARENT_CONSOLE_PID,
    *,
    created: str | None = None,
) -> dict[str, Any]:
    """Une ligne synthétique de la table des processus (forme de Win32_Process) ; ``created`` : date de création ISO."""
    row: dict[str, Any] = {"ProcessId": pid, "ParentProcessId": parent, "Name": name, "CommandLine": line}
    row["ExecutablePath"] = exe
    if created is not None:
        row["CreationDate"] = created
    return row


def api_serve_processes(
    root: str = FAKE_ROOT, base: str = "C:\\Python\\cpython-3.13\\python.exe"
) -> list[dict[str, Any]]:
    """Les processus de ``traderia api serve`` selon l'hypothèse H-OBS-1 (non vérifiée)."""
    venv = f"{root}\\.venv\\Scripts\\python.exe"
    tail = f'"{root}\\.venv\\Scripts\\traderia.exe" api serve'
    return [
        process(5100, "python.exe", f'"{venv}" {tail}', venv, parent=5090),
        process(5101, "python.exe", f'"{base}"  {tail}', base, parent=5100),
    ]


def own_line(script: Path = LOOP_SCRIPT, extra: str = "") -> str:
    """Ligne de commande d'un lancement conforme (forme du runbook)."""
    return (
        '"C:\\WINDOWS\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -NoProfile -File '
        f'"{script}" -Dossier "D:\\Observation" -Accounts "config\\demo\\accounts.yaml" '
        f'-Compliance "config\\compliance.yaml"{extra}'
    )


def issue_finished(code: int = 0) -> str:
    return json.dumps(
        {
            "issue": "terminé",
            "code_sortie": code,
            "debut_utc": "{debut}",
            "fin_utc": "{fin}",
            "delai_s": 120,
            "attente_prudentielle_s": 60,
            "debut_attente_utc": "{attente}",
            "fin_attente_utc": "{debut}",
        },
        ensure_ascii=False,
        indent=2,
    )


def issue_interrupted() -> str:
    return json.dumps(
        {
            "issue": "interrompu",
            "code_sortie": None,
            "debut_utc": "{debut}",
            "fin_utc": "{fin}",
            "delai_s": 120,
            "processus_arretes": 1,
            "non_arretes": 0,
            "lanceur_termine": True,
            "attente_prudentielle_s": 60,
            "debut_attente_utc": "{attente}",
            "fin_attente_utc": "{debut}",
        },
        ensure_ascii=False,
        indent=2,
    )


def issue_refused() -> str:
    return json.dumps(
        {
            "issue": "refusé",
            "motif": "AUTRE_PROCESSUS_PYTHON",
            "verification": "avant_attente",
            "processus": [{"pid": 5100, "image": "python.exe"}],
            "attente_prudentielle_s": 60,
            "debut_attente_utc": None,
            "fin_attente_utc": None,
        },
        ensure_ascii=False,
        indent=2,
    )


REPORT_OBSERVED = json.dumps(
    {
        "result": "observé",
        "data_origin": "SIMULATED",
        "account": "compte de démo A",
        "controls": "contrôles 1 à 6 du texte n° 2 satisfaits au rattachement",
        "palier": "rattachement",
        "terminal_build": 4000,
    },
    ensure_ascii=True,
    indent=2,
)
REPORT_REFUSED = json.dumps(
    {"result": "refus", "data_origin": "SIMULATED", "palier": None, "reasons": ["INTERNAL_SERVER_LISTENING"]},
    ensure_ascii=True,
    indent=2,
)


@dataclass
class Outcome:
    """Ce que fait le faux lanceur à une invocation : fichiers écrits dans ``en-cours``, code, durée."""

    exit: int = 0
    issue: str | None = field(default_factory=issue_finished)
    report: str | None = REPORT_OBSERVED
    alive: bool = False
    seconds: int = 125  # durée du passage sur la fausse horloge (60 s d'attente prudentielle compris)
    start_offset: float = 60.7  # ``debut_utc`` : début du passage + attente prudentielle, avec une fraction
    start: str | None = None  # ``debut_utc`` imposé (texte ISO), à la place du calcul
    end: str | None = None  # ``fin_utc`` imposé
    tamper: bool = False  # le faux lanceur modifie le fichier du lanceur pendant le passage

    def as_json(self) -> dict[str, Any]:
        return {
            "exit": self.exit,
            "issue": self.issue,
            "report": self.report,
            "alive": self.alive,
            "seconds": self.seconds,
            "start_offset": self.start_offset,
            "start": self.start,
            "end": self.end,
            "tamper": self.tamper,
        }


H_OBS_1_RECORD_NAME = "h-obs-1.local.json"
SETTING_NAME = "observation-loop.local.json"


@dataclass
class Bench:
    """Un dossier d'observation, des réglages, un faux lanceur ; ``run`` exécute la boucle une fois."""

    tmp_path: Path
    period: str = "240"
    own: str | None = field(default_factory=own_line)
    invocation: str = "&"
    tables: list[list[dict[str, Any]]] = field(default_factory=lambda: [[]])
    outcomes: list[Outcome] = field(default_factory=lambda: [Outcome()])
    clock: list[str] | None = None  # heures forcées, une par lecture ; sinon la fausse horloge avance
    setting: str | None = None
    record: str | None = "valid"
    fail_move_at: int = 0  # numéro (1-based) du déplacement qui échoue ; 0 : aucun
    clock_back: bool = False  # après la première attente, l'horloge recule d'une heure
    junction: str = ""  # "folder" ou "in_progress" : ce dossier est une jonction (point d'analyse)
    launcher_text: str = "# faux lanceur du banc\r\n"
    expected_launcher_sha: str | None = None
    expected_origin: str | None = "SIMULATED"  # provenance attendue des rapports ; None : paramètre omis
    refuse_stop: list[int] = field(default_factory=list)  # PID dont l'arrêt échoue

    def __post_init__(self) -> None:
        self.folder = self.tmp_path / "Observation"
        self.in_progress = self.folder / "en-cours"
        if self.junction == "folder":
            target = self.tmp_path / "cible"
            (target / "en-cours").mkdir(parents=True)
            make_junction(self.folder, target)
        elif self.junction == "in_progress":
            target = self.tmp_path / "cible-en-cours"
            target.mkdir()
            self.folder.mkdir()
            make_junction(self.in_progress, target)
        else:
            self.in_progress.mkdir(parents=True)
        self.config = self.tmp_path / "config-ops"
        self.config.mkdir()
        self.launcher = self.tmp_path / "observation-launch.ps1"
        # avec BOM, comme le vrai lanceur : sans BOM, PowerShell 5.1 lit le script en ANSI (« terminé » abîmé)
        self.launcher.write_text(self.launcher_text, encoding="utf-8-sig")

    @property
    def setting_path(self) -> Path:
        return self.config / SETTING_NAME

    @property
    def record_path(self) -> Path:
        return self.config / H_OBS_1_RECORD_NAME

    def _write_inputs(self) -> None:
        if self.setting is not None and not self.setting_path.exists():
            self.setting_path.write_text(self.setting, encoding="utf-8")
        if self.record == "valid" and not self.record_path.exists():  # écrit une fois : une seconde exécution le relit
            self.record_path.write_text(record(), encoding="utf-8")
        elif self.record is not None and not self.record_path.exists():
            self.record_path.write_text(self.record, encoding="utf-8")

    def run(self, *, real_launch: bool = False) -> dict[str, Any]:
        self._write_inputs()
        data = {
            "tables": self.tables,
            "outcomes": [o.as_json() for o in self.outcomes],
            "clock": self.clock,
            "start": START,
            "fail_move_at": self.fail_move_at,
            "clock_back": self.clock_back,
            "own": self.own,
            "refuse_stop": self.refuse_stop,
        }
        data_file = self.tmp_path / "bench-data.json"
        data_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        expected = self.expected_launcher_sha or sha256_file(self.launcher)
        lancer = "$lancerReel" if real_launch else "$lancerFaux"
        script = BENCH_SCRIPT.format(
            module=ps_quote(str(LOOP_MODULE)),
            data=ps_quote(str(data_file)),
            folder=ps_quote(str(self.folder)),
            period=ps_quote(self.period),
            script_path=ps_quote(str(LOOP_SCRIPT)),
            invocation=ps_quote(self.invocation),
            root=ps_quote(FAKE_ROOT),
            launcher=ps_quote(str(self.launcher)),
            launcher_sha=ps_quote(expected),
            origin=self._origin_argument(),
            setting=ps_quote(str(self.setting_path)),
            record=ps_quote(str(self.record_path)),
            self_pid=SELF_PID,
            lancer=lancer,
        )
        done = run_powershell(script, self.tmp_path)
        assert done.returncode == 0, done.stderr + done.stdout
        lines = [line for line in done.stdout.splitlines() if line.startswith("BENCH ")]
        assert len(lines) == 1, done.stdout + done.stderr
        result: dict[str, Any] = json.loads(lines[0][len("BENCH ") :])
        result["stdout"] = done.stdout
        return result

    def _origin_argument(self) -> str:
        if self.expected_origin is None:
            return ""
        return "-ProvenanceAttendue " + ps_quote(self.expected_origin) + " "

    def final_names(self) -> list[str]:
        return sorted(p.name for p in self.folder.iterdir() if p.is_file())

    def in_progress_names(self) -> list[str]:
        return sorted(p.name for p in self.in_progress.iterdir())


def h_obs_1_form() -> list[dict[str, str]]:
    """La forme H-OBS-1 telle que le constat la reprend (gabarits, aucun chemin personnel)."""
    tail = '"{racine}\\.venv\\Scripts\\traderia.exe" api serve'
    return [
        {
            "role": "venv",
            "image": "python.exe",
            "executable": "{racine}\\.venv\\Scripts\\python.exe",
            "parent": "",
            "ligne": '"{executable}" ' + tail,
        },
        {
            "role": "base",
            "image": "python.exe",
            "executable": "{hors-racine}",
            "parent": "venv",
            "ligne": '"{executable}"  ' + tail,
        },
    ]


def h_obs_1_sha256(form: Sequence[dict[str, str]] | None = None) -> str:
    """Sérialisation canonique : une ligne par processus, champs séparés par une tabulation, UTF-8 sans BOM."""
    entries = h_obs_1_form() if form is None else form
    keys = ("role", "image", "executable", "parent", "ligne")
    text = "\n".join("\t".join(entry[key] for key in keys) for entry in entries)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def record(**over: Any) -> str:
    content: dict[str, Any] = {
        "hypothese": "H-OBS-1",
        "statut": "vérifiée",
        "forme": h_obs_1_form(),
        "forme_sha256": h_obs_1_sha256(),
    }
    content.update(over)
    return json.dumps(content, ensure_ascii=False, indent=2)


BENCH_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
Import-Module {module} -Force
$donnees = [IO.File]::ReadAllText({data}, [Text.Encoding]::UTF8) | ConvertFrom-Json
$global:Journal = New-Object System.Collections.Generic.List[string]
$global:Console = New-Object System.Collections.Generic.List[string]
$global:Maintenant = [DateTime]::Parse($donnees.start, [Globalization.CultureInfo]::InvariantCulture,
    [Globalization.DateTimeStyles]::RoundtripKind)
$global:Lectures = 0
$global:Tables = @($donnees.tables)
$global:TableLue = 0
$global:Invocations = 0
$global:Deplacements = 0

$horloge = {{
    $global:Lectures += 1
    if ($null -ne $donnees.clock) {{
        $i = [Math]::Min($global:Lectures - 1, @($donnees.clock).Count - 1)
        return [DateTime]::Parse(@($donnees.clock)[$i], [Globalization.CultureInfo]::InvariantCulture,
            [Globalization.DateTimeStyles]::RoundtripKind)
    }}
    return $global:Maintenant
}}
$attendre = {{
    param([double]$secondes)
    $global:Journal.Add('attendre ' + [int]$secondes)
    $global:Maintenant = $global:Maintenant.AddSeconds($secondes)
    if ($donnees.clock_back) {{ $global:Maintenant = $global:Maintenant.AddHours(-1) }}
}}
$ligne = {{ $global:Journal.Add('ligne'); return $donnees.own }}
$table = {{
    $global:Journal.Add('table')
    $i = [Math]::Min($global:TableLue, $global:Tables.Count - 1)
    $global:TableLue += 1
    $lue = @($global:Tables[$i])
    if ($lue.Count -eq 1 -and $lue[0] -is [string]) {{ throw 'table illisible (banc)' }}
    return @($global:Tables[$i])
}}
$ecrire = {{ param([string]$texte) $global:Console.Add($texte) }}
$deplacer = {{
    param([string]$source, [string]$cible)
    $global:Deplacements += 1
    $global:Journal.Add('deplacer ' + [IO.Path]::GetFileName($source) + ' -> ' + [IO.Path]::GetFileName($cible))
    if ($donnees.fail_move_at -eq $global:Deplacements) {{ throw 'déplacement refusé par le banc' }}
    [IO.File]::Move($source, $cible)
}}
$lancerFaux = {{
    param([string]$lanceur, [string[]]$arguments)
    $global:Invocations += 1
    $global:Journal.Add('lancer ' + ($arguments -join ' | '))
    $i = [Math]::Min($global:Invocations - 1, @($donnees.outcomes).Count - 1)
    $o = @($donnees.outcomes)[$i]
    $rapport = $arguments[[Array]::IndexOf($arguments, '-Rapport') + 1]
    $issue = [IO.Path]::ChangeExtension($rapport, '.issue.json')
    $erreurs = [IO.Path]::ChangeExtension($rapport, '.stderr.txt')
    $attente = $global:Maintenant
    $debutTexte = $global:Maintenant.AddSeconds([double]$o.start_offset).ToString('o')
    $global:Maintenant = $global:Maintenant.AddSeconds([int]$o.seconds)
    $finTexte = $global:Maintenant.ToString('o')
    if ($null -ne $o.start) {{ $debutTexte = [string]$o.start }}
    if ($null -ne $o.end) {{ $finTexte = [string]$o.end }}
    $utf8 = New-Object Text.UTF8Encoding($false)
    if ($o.tamper) {{ [IO.File]::AppendAllText($lanceur, '# modifié', $utf8) }}
    [IO.File]::WriteAllText($erreurs, '', $utf8)
    if ($null -ne $o.report) {{ [IO.File]::WriteAllText($rapport, [string]$o.report, $utf8) }}
    if ($null -ne $o.issue) {{
        $texte = ([string]$o.issue).Replace('{{debut}}', $debutTexte).Replace('{{fin}}', $finTexte)
        $texte = $texte.Replace('{{attente}}', $attente.ToString('o'))
        [IO.File]::WriteAllText($issue, $texte, $utf8)
    }}
    $p = [pscustomobject]@{{ Id = 9000 + $global:Invocations; ExitCode = [int]$o.exit; Vivant = [bool]$o.alive }}
    $attendreSortie = {{ param([int]$ms) $global:Journal.Add('attente-sortie ' + $ms); return (-not $this.Vivant) }}
    $p | Add-Member -MemberType ScriptMethod -Name WaitForExit -Value $attendreSortie
    return $p
}}
$arreter = {{
    param([int]$id)
    $global:Journal.Add('arreter ' + $id)
    if (@($donnees.refuse_stop) -contains $id) {{ throw 'arrêt refusé par le banc' }}
}}
$lancerReel = & (Get-Module observation-loop) {{ ${{function:Start-LauncherProcess}} }}

$resultat = Invoke-ObservationLoop -Dossier {folder} -Accounts 'config\demo\accounts.yaml' `
    -Compliance 'config\compliance.yaml' -PeriodeMinutes {period} -ScriptPath {script_path} `
    -InvocationName {invocation} -Racine {root} -Lanceur {launcher} -EmpreinteLanceur {launcher_sha} `
    -Reglage {setting} -Constat {record} -ProcessusPropre {self_pid} {origin}`
    -LireLigneDeCommande $ligne -LireProcessus $table -Horloge $horloge -Attendre $attendre `
    -Lancer {lancer} -Deplacer $deplacer -Ecrire $ecrire -Arreter $arreter
$sortie = [ordered]@{{
    code = $resultat.Code
    motif = $resultat.Motif
    passages = $resultat.Passages
    prouves = $resultat.Prouves
    invocations = $global:Invocations
    journal = @($global:Journal)
    console = @($global:Console)
}}
'BENCH ' + ($sortie | ConvertTo-Json -Depth 6 -Compress)
"""
