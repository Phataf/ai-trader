"""``traderia api serve-sim`` : l'API de lecture de SIMULATION, sur 8766, lit DEV-SIM et rien d'autre.

Port et rôle ne se choisissent pas ; aucun mot de passe, aucun coffre, aucun fichier de comptes du propriétaire ; la
moindre différence d'hôte, de port, de base, de ``sslmode``, de type, de rôle, de révision ou de droits est un refus
nommé, et rien n'écoute. L'API du propriétaire (8765) ne change pas. Aucun test n'ouvre de connexion."""

from __future__ import annotations

import importlib
import inspect
import io
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from typer.testing import CliRunner

from traderia.api import read as r
from traderia.api import serve as serve_rules
from traderia.cli import api as api_cli
from traderia.cli import app as cli
from traderia.core.contracts.enums import DataOrigin
from traderia.core.provenance import EnvironmentKind
from traderia.observability.logging import configure_logging
from traderia.storage.db import simulation
from traderia.storage.db.migrate import head_revision
from traderia.storage.db.settings import DatabaseSettings
from traderia.storage.db.simulation import DatabaseFacts, SimulationDatabaseRefusedError

pytestmark = pytest.mark.unit

runner = CliRunner()

ROOT = Path(__file__).resolve().parents[2]
SHIPPED = ROOT / "config" / "ops" / "api-sim.yaml"
SETTINGS = DatabaseSettings(
    host="127.0.0.1",
    port=5436,
    database="traderia_sim",
    admin_role="traderia_sim_admin",
    sslmode="disable",
    container_name="traderia-sim-pg16",
)
FACTS = DatabaseFacts(
    database="traderia_sim",
    session_role="tia_ui",
    current_role="tia_ui",
    kind=EnvironmentKind.SIMULATION,
    revision=head_revision(),
)
ALEMBIC_READS = ("lecture en trop public.alembic_version.version_num", "table public.alembic_version:SELECT")


def sim() -> Any:
    return importlib.import_module("traderia.api.simulation_serve")


class FakeEngine:
    def __init__(self) -> None:
        self.disposed = False

    def connect(self) -> Any:
        class Connection:
            def __enter__(self) -> Connection:
                return self

            def __exit__(self, *_: object) -> None:
                return None

        return Connection()

    def dispose(self) -> None:
        self.disposed = True


class Served:
    """Ce que la commande a voulu servir."""

    def __init__(self) -> None:
        self.apps: list[Any] = []
        self.plans: list[Any] = []

    def __call__(self, app: Any, plan: Any) -> None:
        self.apps.append(app)
        self.plans.append(plan)


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> Served:
    def never(*_: object, **__: object) -> Any:
        raise AssertionError("aucun coffre, aucun mot de passe, aucun fichier du propriétaire")

    recorder = Served()
    for name in ("open_secret_store", "role_password", "load_declared_accounts", "load_observation_config", "connect"):
        monkeypatch.setattr(api_cli, name, never)
    monkeypatch.setattr(simulation, "make_engine", never)
    monkeypatch.setattr(api_cli, "run_server", recorder)
    return recorder


def _opened(monkeypatch: pytest.MonkeyPatch) -> list[DatabaseSettings]:
    seen: list[DatabaseSettings] = []

    def opening(settings: DatabaseSettings, **_: object) -> Any:
        seen.append(settings)
        return FakeEngine()

    monkeypatch.setattr(api_cli, "open_simulation_api_engine", opening)
    return seen


# --- port, adresse, rôle -----------------------------------------------------------------------------------------


def test_the_simulation_api_listens_on_8766_with_the_simulated_origin(
    monkeypatch: pytest.MonkeyPatch, served: Served
) -> None:
    opened = _opened(monkeypatch)
    result = runner.invoke(cli.app, ["api", "serve-sim"])
    assert result.exit_code == 0, result.output
    (plan,) = served.plans
    assert (plan.host, plan.port, plan.role) == ("127.0.0.1", 8766, "tia_ui")
    assert plan.origin is DataOrigin.SIMULATED
    assert [(s.host, s.port, s.database, s.sslmode) for s in opened] == [("127.0.0.1", 5436, "traderia_sim", "disable")]
    assert "SIMULATION" in result.output
    assert "8766" in result.output


def test_neither_the_port_nor_the_role_is_an_option() -> None:
    parameters = set(inspect.signature(api_cli.serve_sim).parameters)
    assert parameters == {"host", "settings"}


def test_a_port_option_is_rejected_before_anything(monkeypatch: pytest.MonkeyPatch, served: Served) -> None:
    opened = _opened(monkeypatch)
    result = runner.invoke(cli.app, ["api", "serve-sim", "--port", "8765"])
    assert result.exit_code != 0
    assert not opened
    assert not served.plans


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.20", "localhost"])  # noqa: S104 - adresses refusées
def test_a_non_loopback_host_is_refused_before_any_connection(
    host: str, monkeypatch: pytest.MonkeyPatch, served: Served
) -> None:
    opened = _opened(monkeypatch)
    result = runner.invoke(cli.app, ["api", "serve-sim", "--host", host])
    assert result.exit_code == 1
    assert "boucle locale seulement" in result.output
    assert not opened
    assert not served.plans


def test_the_owner_api_port_is_unchanged_and_distinct() -> None:
    assert serve_rules.DEFAULT_PORT == 8765
    assert sim().SIMULATION_API_PORT == 8766


@pytest.mark.parametrize("simulation", [False, True], ids=["operationnelle", "simulation"])
def test_the_owner_api_plan_refuses_the_simulation_port(simulation: bool) -> None:
    """Sinon l'interface réglée sur 8766 nommerait « API de simulation » au-dessus des données du propriétaire."""
    with pytest.raises(serve_rules.ApiServeRefusedError, match="serve-sim"):
        serve_rules.plan_serve(host="127.0.0.1", port=8766, simulation=simulation)


@pytest.mark.parametrize("flags", [[], ["--simulation"]], ids=["operationnelle", "simulation"])
def test_the_owner_api_command_refuses_8766_before_any_connection(flags: list[str], served: Served) -> None:
    result = runner.invoke(cli.app, ["api", "serve", "--port", "8766", *flags])
    assert result.exit_code == 1, result.output
    assert "8766" in result.output
    assert "serve-sim" in result.output
    assert not served.plans  # ``served`` : toute lecture du coffre ou d'un fichier du propriétaire échouerait aussi


# --- cible exacte ------------------------------------------------------------------------------------------------


def test_the_shipped_settings_are_dev_sim_exactly() -> None:
    settings = sim().load_simulation_api_settings(SHIPPED)
    assert (settings.host, settings.port, settings.database) == ("127.0.0.1", 5436, "traderia_sim")
    assert settings.sslmode == "disable"
    assert simulation.simulation_refusals(settings, FACTS, "tia_ui") == ()
    assert "password" not in SHIPPED.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("key", "value", "named"),
    [
        ("host", "127.0.0.2", "hôte"),
        ("port", "5434", "port"),
        ("database", "traderia_dev", "base"),
        ("sslmode", "prefer", "sslmode"),
    ],
)
def test_another_target_is_refused_by_name_before_any_connection(
    key: str, value: str, named: str, served: Served, tmp_path: Path
) -> None:
    lines = SHIPPED.read_text(encoding="utf-8").splitlines()
    changed = [f"  {key}: {value}" if line.startswith(f"  {key}:") else line for line in lines]
    assert changed != lines
    path = tmp_path / "api-sim.yaml"
    path.write_text("\n".join(changed) + "\n", encoding="utf-8")
    result = runner.invoke(cli.app, ["api", "serve-sim", "--settings", str(path)])
    assert result.exit_code == 1, result.output
    assert "base de simulation refusée" in result.output
    assert named in result.output
    assert not served.plans


@pytest.mark.parametrize(
    ("change", "named"),
    [
        ({"database": "traderia_dev"}, "base"),
        ({"kind": EnvironmentKind.OPERATIONAL}, "SIMULATION"),
        ({"kind": None}, "SIMULATION"),
        ({"current_role": "tia_control"}, "rôle"),
        ({"session_role": "traderia_sim_admin"}, "rôle"),
        ({"revision": "0001"}, "révision"),
        ({"revision": None}, "révision"),
    ],
)
def test_each_fact_of_the_database_is_required(change: dict[str, Any], named: str) -> None:
    engine = FakeEngine()
    guard = partial(
        simulation.open_simulation_engine,
        connect=lambda *_: cast(Engine, engine),
        read=lambda _engine: replace(FACTS, **change),
    )
    with pytest.raises(SimulationDatabaseRefusedError, match=named):
        sim().open_simulation_api_engine(SETTINGS, open_engine=guard, deviations=lambda *_: [])
    assert engine.disposed


# --- droits ------------------------------------------------------------------------------------------------------


def _open(deviations: Any) -> tuple[FakeEngine, Any]:
    engine = FakeEngine()
    return engine, partial(
        sim().open_simulation_api_engine,
        SETTINGS,
        open_engine=lambda _settings, _role: engine,
        deviations=deviations,
    )


def test_the_alembic_revision_grant_of_dev_sim_is_the_only_extra_read() -> None:
    engine, opening = _open(lambda *_: list(ALEMBIC_READS))
    assert opening() is engine
    assert not engine.disposed


@pytest.mark.parametrize(
    "extra",
    [
        "écriture public.alembic_version.version_num:UPDATE",
        "table public.alembic_version:INSERT",
        "lecture en trop tia.intents.payload",
        "écriture tia.environment.kind:UPDATE",
        "attribut superutilisateur",
        "membre de tia_control",
    ],
)
def test_any_other_right_refuses_and_names_it(extra: str) -> None:
    engine, opening = _open(lambda *_: [*ALEMBIC_READS, extra])
    with pytest.raises(SimulationDatabaseRefusedError) as refused:
        opening()
    assert extra in str(refused.value)
    assert engine.disposed


def test_an_unreadable_catalogue_is_a_refusal() -> None:
    def broken(*_: object) -> list[str]:
        raise RuntimeError("secret de connexion")

    engine, opening = _open(broken)
    with pytest.raises(SimulationDatabaseRefusedError, match="lecture impossible") as refused:
        opening()
    assert "secret de connexion" not in str(refused.value)
    assert engine.disposed


def test_a_refused_base_exits_without_listening(monkeypatch: pytest.MonkeyPatch, served: Served) -> None:
    def refuse(_settings: DatabaseSettings, **_: object) -> Any:
        raise SimulationDatabaseRefusedError(("base sans type SIMULATION",))

    monkeypatch.setattr(api_cli, "open_simulation_api_engine", refuse)
    result = runner.invoke(cli.app, ["api", "serve-sim"])
    assert result.exit_code == 1
    assert "base sans type SIMULATION" in result.output
    assert not served.plans


# --- rien du propriétaire ----------------------------------------------------------------------------------------


def test_the_served_api_reads_no_owner_file(monkeypatch: pytest.MonkeyPatch, served: Served) -> None:
    class Repository:
        def __init__(self, _engine: object) -> None:
            pass

        def environment(self) -> r.EnvironmentRow:
            raise r.ReadUnavailableError("OperationalError", "08006")

        def latest_snapshots(self) -> tuple[()]:
            return ()

        def latest_clocks(self) -> tuple[()]:
            return ()

    _opened(monkeypatch)
    monkeypatch.setattr(api_cli, "PgReadRepository", Repository)
    stream = io.StringIO()  # le flux de CliRunner est fermé après la commande : les requêtes journalisent ici
    monkeypatch.setattr(api_cli, "configure_logging", lambda **kw: configure_logging(stream=stream, **kw))
    assert runner.invoke(cli.app, ["api", "serve-sim"]).exit_code == 0
    (app,) = served.apps
    client = TestClient(app, base_url="http://127.0.0.1:8766")
    assert client.get("/api/v1/accounts").status_code == 200  # aucun fichier de comptes lu (``never`` sinon)
    assert client.post("/api/v1/accounts").status_code == 405
