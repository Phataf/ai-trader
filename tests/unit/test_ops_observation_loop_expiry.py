"""Lanceur encore vivant après la borne de 240 s (corrections avant lancement, point d).

La boucle applique la politique du lanceur à 120 s, un cran plus haut :

- elle n'arrête que des PID retenus dans une table relue après la borne, dont la date de création est postérieure au
  départ du passage (aucun PID réutilisé) : le lanceur qu'elle a démarré, puis ses descendants nés après ce départ ;
- les plus profonds d'abord, le lanceur en dernier ;
- jamais ``terminal64.exe`` ni ce qui en descend ;
- jamais ``uv`` lui-même, comme le lanceur : uv sort de lui-même quand son enfant Python est arrêté, et l'arrêter
  laisserait cet enfant orphelin ;
- après une attente de 10 s, une table relue : tout processus retenu encore présent, ou un arrêt refusé, donne
  ``LANCEUR_NON_ARRETE`` ; sinon ``LANCEUR_VIVANT``. Code 3 dans les deux cas, arrêt définitif, jamais de relance.

Tables, horloge et arrêts sont ceux du banc : aucun processus réel n'est lu ni arrêté.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from tests.ops_loop_support import BENCH_SCRIPT, LOOP_MODULE, SELF_PID, WINDOWS, Bench, Outcome, process

pytestmark = pytest.mark.unit

LAUNCHER_PID = 9001  # premier processus rendu par le faux lancement du banc
AFTER = "2026-12-21T09:00:01Z"  # né après le départ du passage (09:00:00 sur la fausse horloge)
BEFORE = "2026-12-21T08:59:00Z"  # né avant : jamais retenu


def _tree(launcher_created: str = AFTER) -> list[dict[str, Any]]:
    """Lanceur, uv, Python et son enfant, terminal et son enfant (H-OBS-1 : uv lance Python)."""
    return [
        process(
            LAUNCHER_PID, "powershell.exe", "powershell.exe -File l.ps1", parent=SELF_PID, created=launcher_created
        ),
        process(9101, "uv.exe", "uv run --no-sync python -m x", parent=LAUNCHER_PID, created=AFTER),
        process(9102, "python.exe", "python -m x", parent=9101, created=AFTER),
        process(9103, "conhost.exe", "conhost.exe", parent=9102, created=AFTER),
        process(9104, "terminal64.exe", "terminal64.exe /portable", parent=9102, created=AFTER),
        process(9105, "crashpad.exe", "crashpad.exe", parent=9104, created=AFTER),
    ]


def _stops(result: dict[str, Any]) -> list[int]:
    return [int(line.split()[1]) for line in result["journal"] if line.startswith("arreter ")]


@WINDOWS
def test_the_launcher_and_its_descendants_are_stopped_deepest_first(tmp_path: Path) -> None:
    gone = [row for row in _tree() if row["ProcessId"] in {9104, 9105}]  # le terminal reste, jamais arrêté
    bench = Bench(tmp_path, outcomes=[Outcome(alive=True)], tables=[[], _tree(), gone])
    result = bench.run()
    assert (result["code"], result["motif"], result["invocations"]) == (3, "LANCEUR_VIVANT", 1)
    assert _stops(result) == [9103, 9102, LAUNCHER_PID]
    assert bench.final_names() == []


@WINDOWS
def test_uv_and_the_terminal_are_never_stopped(tmp_path: Path) -> None:
    result = Bench(tmp_path, outcomes=[Outcome(alive=True)], tables=[[], _tree(), []]).run()
    assert not {9101, 9104, 9105} & set(_stops(result))


@WINDOWS
def test_a_reused_launcher_pid_is_never_stopped(tmp_path: Path) -> None:
    result = Bench(tmp_path, outcomes=[Outcome(alive=True)], tables=[[], _tree(BEFORE), _tree(BEFORE)]).run()
    assert _stops(result) == []  # ni ce PID réutilisé, ni ses « enfants » : le lanceur du passage est déjà sorti
    assert (result["code"], result["motif"]) == (3, "LANCEUR_VIVANT")


@WINDOWS
def test_a_descendant_born_before_the_pass_is_never_stopped(tmp_path: Path) -> None:
    tree = _tree()
    tree[2] = process(9102, "python.exe", "python -m x", parent=9101, created=BEFORE)
    result = Bench(tmp_path, outcomes=[Outcome(alive=True)], tables=[[], tree, []]).run()
    assert _stops(result) == [LAUNCHER_PID]


@WINDOWS
def test_a_refused_stop_ends_with_launcher_not_stopped(tmp_path: Path) -> None:
    bench = Bench(tmp_path, outcomes=[Outcome(alive=True)], tables=[[], _tree(), []], refuse_stop=[9102])
    result = bench.run()
    assert _stops(result) == [9103, 9102, LAUNCHER_PID]  # un refus n'empêche pas les arrêts suivants
    assert (result["code"], result["motif"], result["invocations"]) == (3, "LANCEUR_NON_ARRETE", 1)


@WINDOWS
def test_a_retained_process_still_present_ends_with_launcher_not_stopped(tmp_path: Path) -> None:
    survivor = [row for row in _tree() if row["ProcessId"] == 9102]
    result = Bench(tmp_path, outcomes=[Outcome(alive=True)], tables=[[], _tree(), survivor]).run()
    assert (result["code"], result["motif"]) == (3, "LANCEUR_NON_ARRETE")


@WINDOWS
def test_no_pass_follows_an_expired_launcher(tmp_path: Path) -> None:
    result = Bench(tmp_path, outcomes=[Outcome(alive=True), Outcome()], tables=[[], _tree(), []]).run()
    assert result["invocations"] == 1


def test_stop_process_is_only_the_default_of_the_injected_stop() -> None:
    module = LOOP_MODULE.read_text("utf-8-sig")
    assert len(re.findall(r"Stop-Process", module)) == 1
    assert re.search(r"\[scriptblock\]\$Arreter = \{[^}]*Stop-Process -Id \(\[int\]\$id\) -Force", module)
    assert "taskkill" not in module.lower() and ".kill(" not in module.lower()


def test_the_bench_always_injects_the_stop() -> None:
    # Aucun test, lancement réel compris, n'atteint le vrai Stop-Process : chaque appel du banc passe -Arreter.
    calls = re.split(r"(?=Invoke-ObservationLoop\b)", BENCH_SCRIPT)[1:]
    assert calls
    for call in calls:
        command = call[: call.index("\n$sortie")] if "\n$sortie" in call else call
        assert "-Arreter $arreter" in command
