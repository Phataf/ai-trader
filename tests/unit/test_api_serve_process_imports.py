"""Le processus de ``traderia api serve`` n'importe ni n'appelle MetaTrader5 (K1, voie 1, condition 3 du propriétaire).

Le contrat import-linter couvre le paquet ``traderia.api`` ; ce test couvre le **processus** : la ligne de commande
charge des modules de ``traderia.mt5`` (comptes, pont du gardien, verrous) par d'autres commandes de la CLI. Une sonde
lancée dans un interpréteur neuf :

- refuse, avant tout import, de prouver quoi que ce soit si ``MetaTrader5`` est déjà chargé (garde) ;
- bloque et note toute tentative d'import de ``MetaTrader5`` par un chercheur placé en tête de ``sys.meta_path`` : le
  paquet officiel n'est jamais chargé, même installé, donc ni appelé ;
- construit l'application par le chemin de ``traderia api serve`` (entrée ``traderia.cli.app``), en mode simulation,
  avec un dossier de passages synthétique, sans base (connexion, contrôle de démarrage et de rôle remplacés) et sans
  démarrer le serveur, puis sert ``GET /api/v1/observation`` en mémoire ;
- rend la liste des tentatives, des modules ``MetaTrader5`` chargés et des modules ``traderia.mt5`` chargés.

Un test statique vérifie en plus que les deux contrats import-linter qui portent cette règle existent toujours, sans
import indirect toléré ni import ignoré.

Un test témoin appelle l'import tardif du connecteur sous le même chercheur : la sonde doit le voir, ce qui prouve
qu'elle sait échouer. Aucun terminal, aucune connexion, aucun ordre, aucune base.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

from traderia.api.serve import DEFAULT_HOST, DEFAULT_PORT, plan_serve

ROOT = Path(__file__).resolve().parents[2]

_PROBE = r"""
import importlib.abc
import json
import sys

ATTEMPTS = []


def _official(name):
    return name == "MetaTrader5" or name.startswith("MetaTrader5.")


class _Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if _official(name):
            ATTEMPTS.append(name)
            raise ImportError("MetaTrader5 bloqué par la sonde")
        return None


preloaded = sorted(name for name in sys.modules if _official(name))
if preloaded:
    print(json.dumps({"preloaded": preloaded}))
    sys.exit(0)
sys.meta_path.insert(0, _Block())

mode, observation, kind = sys.argv[1], sys.argv[2], sys.argv[3]

from typer.testing import CliRunner

from traderia.cli import api as api_cli
from traderia.cli import app as cli
from traderia.core.provenance import EnvironmentKind

from sqlalchemy.exc import OperationalError


class _NoBase:  # aucune base : toute lecture échoue comme une base injoignable

    def connect(self):
        raise OperationalError("SELECT 1", {}, ConnectionError("aucune base dans la sonde"))

    begin = connect


built = []
api_cli.connect = lambda *_args: _NoBase()
origins = []


def _check_startup(_engine, origin):
    origins.append(origin.value)
    return EnvironmentKind.SIMULATION if kind == "simulation" else EnvironmentKind.OPERATIONAL


def _no_vault(*_args):
    raise RuntimeError("coffre ouvert dans la sonde")


api_cli.check_startup = _check_startup
api_cli.open_secret_store = _no_vault
api_cli.check_role = lambda *_args: None
api_cli.run_server = lambda app, _plan: built.append(app)

flags = ["--simulation"] if kind == "simulation" else []  # sans option : la commande réelle du propriétaire
result = CliRunner().invoke(cli.app, ["api", "serve", *flags, "--observation", observation])
served = {}
if built:
    from fastapi.testclient import TestClient

    response = TestClient(built[0], base_url="http://127.0.0.1:8765").get("/api/v1/observation")
    body = response.json()
    series = body.get("series") or {}
    served = {"status": response.status_code, "freshness": series.get("freshness")}

if mode == "control":
    from traderia.mt5.official import OfficialModuleUnavailableError, load_official_module

    try:
        load_official_module()
    except OfficialModuleUnavailableError:
        pass

print(
    json.dumps(
        {
            "preloaded": [],
            "exit_code": result.exit_code,
            "built": [type(app).__name__ for app in built],
            "origins": origins,
            "served": served,
            "attempts": ATTEMPTS,
            "loaded": sorted(name for name in sys.modules if _official(name)),
            "connector_modules": sorted(name for name in sys.modules if name.startswith("traderia.mt5")),
        }
    )
)
"""


def _probe(tmp_path: Path, mode: str, kind: str = "simulation") -> dict[str, Any]:
    passes = tmp_path / "demo-a"
    passes.mkdir()
    config = tmp_path / "d11.local.yaml"
    config.write_text(f"reports_dir: {passes.as_posix()}\nperiod_minutes: 30\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("TRADERIA_TEST_PG", "PG_LOCAL"))}
    done = subprocess.run(  # noqa: S603 - interpréteur courant, sonde écrite ci-dessus, aucune entrée extérieure
        [sys.executable, "-c", _PROBE, mode, str(config), kind],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    report: dict[str, Any] = json.loads(done.stdout.strip().splitlines()[-1])
    if report["preloaded"]:
        pytest.fail(f"MetaTrader5 déjà chargé avant l'appel : aucune preuve possible ({report['preloaded']})")
    return report


@pytest.mark.parametrize("kind", ["simulation", "proprietaire"])
def test_api_serve_process_never_imports_metatrader5(tmp_path: Path, kind: str) -> None:
    """Sans ``--simulation`` (``proprietaire``), c'est la commande réelle du propriétaire : coffre jamais ouvert."""
    report = _probe(tmp_path, "serve", kind)
    assert report["exit_code"] == 0
    expected = plan_serve(host=DEFAULT_HOST, port=DEFAULT_PORT, simulation=kind == "simulation").origin.value
    assert report["origins"] == [expected]
    assert report["built"] == ["FastAPI"]  # l'application a bien été construite par le chemin de la CLI
    assert report["served"] == {"status": 200, "freshness": "NONE"}  # lecteur en série, dossier vide
    assert report["attempts"] == []
    assert report["loaded"] == []
    # Le processus charge bien des modules du connecteur : c'est ce que le contrat import-linter ne couvre pas.
    assert report["connector_modules"], "la CLI ne charge plus aucun module traderia.mt5 : revoir la portée du test"
    assert "traderia.mt5.official" not in report["connector_modules"]


def test_the_probe_sees_an_import_of_metatrader5(tmp_path: Path) -> None:
    """Témoin : l'import tardif du connecteur est vu et bloqué ; le paquet officiel n'est jamais chargé."""
    report = _probe(tmp_path, "control")
    assert report["exit_code"] == 0
    assert report["attempts"] == ["MetaTrader5"]
    assert report["loaded"] == []


def _contract(name: str) -> dict[str, Any]:
    found = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["importlinter"]["contracts"]
    matching = [c for c in found if c["name"] == name]
    assert len(matching) == 1, name
    contract: dict[str, Any] = matching[0]
    assert contract["type"] == "forbidden"
    assert not contract.get("allow_indirect_imports", False)
    assert not contract.get("ignore_imports")
    return contract


def test_the_import_contracts_behind_the_rule_still_hold() -> None:
    only = _contract("Seul le connecteur importe MetaTrader5")
    assert {"traderia.api", "traderia.cli"} <= set(only["source_modules"])
    assert only["forbidden_modules"] == ["MetaTrader5"]
    api = _contract("L'API et l'interface ne passent jamais d'ordre directement")
    assert api["source_modules"] == ["traderia.api"]
    assert "traderia.mt5" in api["forbidden_modules"]
