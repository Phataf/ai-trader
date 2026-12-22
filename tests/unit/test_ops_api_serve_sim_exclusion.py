"""``traderia api serve-sim`` n'est jamais pris pour l'API tolérée à côté de l'observation.

Sa ligne de commande contient le texte ``api serve``, que la boucle cherche pour nommer son refus. L'API de
simulation et la boucle sur A ne tournent jamais ensemble : la boucle s'arrête et le lanceur refuse, avec ou sans la
levée de la règle D11. Bancs existants, tables de processus synthétiques ; aucun fichier de ``ops/`` ne change.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.ops_loop_support import LAUNCHER, WINDOWS, Bench, api_serve_processes
from tests.unit.test_ops_observation_launch_tolerance import _launcher_decision, _loop_motive
from tests.unit.test_ops_observation_loop_run import VALID_SETTING

pytestmark = pytest.mark.unit

_OWNER = api_serve_processes()


def _simulation(offset: int = 0) -> list[dict[str, Any]]:
    """Les processus de ``traderia api serve-sim``, sous la même forme de lancement que ceux de ``api serve``."""
    table = [dict(process) for process in _OWNER]
    for process in table:
        process["CommandLine"] = process["CommandLine"].replace(" api serve", " api serve-sim")
        process["ProcessId"] += offset
    table[1]["ParentProcessId"] = table[0]["ProcessId"]
    return table


ALONE = _simulation()
BESIDE_THE_OWNER_API = [*_OWNER, *_simulation(offset=300)]

CASES = [
    ("seule", ALONE, True, "API_NON_CONFORME"),
    ("seule_sans_levee", ALONE, False, "AUTRE_PROCESSUS_PYTHON"),
    ("avec_api_du_proprietaire", BESIDE_THE_OWNER_API, True, "API_EN_SURNOMBRE"),
    ("avec_api_du_proprietaire_sans_levee", BESIDE_THE_OWNER_API, False, "AUTRE_PROCESSUS_PYTHON"),
]


def test_the_command_lines_really_contain_the_searched_text() -> None:
    assert all("api serve-sim" in process["CommandLine"] for process in ALONE)


@WINDOWS
@pytest.mark.parametrize(("case", "table", "lifted", "motive"), CASES, ids=[c[0] for c in CASES])
def test_the_simulation_api_is_never_tolerated(
    tmp_path: Path, case: str, table: list[dict[str, Any]], lifted: bool, motive: str
) -> None:
    del case
    assert _loop_motive(table, lifted, tmp_path) == motive
    remaining = _launcher_decision(LAUNCHER, table, tolerate=lifted, tmp_path=tmp_path)
    assert remaining == [process["ProcessId"] for process in table]  # le lanceur ne retire rien : il refuse


@WINDOWS
def test_a_running_simulation_api_stops_the_loop(tmp_path: Path) -> None:
    at_start = Bench(tmp_path / "depart", setting=VALID_SETTING, tables=[ALONE]).run()
    assert (at_start["code"], at_start["motif"], at_start["invocations"]) == (2, "API_NON_CONFORME", 0)
    later = Bench(tmp_path / "ensuite", setting=VALID_SETTING, tables=[[], ALONE]).run()
    assert (later["code"], later["motif"], later["invocations"]) == (3, "API_NON_CONFORME", 1)
