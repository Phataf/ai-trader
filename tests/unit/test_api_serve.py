"""``traderia api serve`` (jalon 4.2) : chaque garde-fou exigé par la coordination a son test de refus.

Boucle locale par défaut, autre adresse seulement par option explicite ; rôle ``tia_ui`` seulement ; aucun chemin
vers le mode réel et ``check_startup`` appelé avec la bonne provenance ; aucun secret en argument ni en journal.
"""

from __future__ import annotations

import inspect
import io
import secrets
from pathlib import Path
from typing import Any

import pytest
import typer
from sqlalchemy.exc import OperationalError
from typer.testing import CliRunner

from traderia.api import serve as serve_rules
from traderia.api.serve import ApiServeRefusedError, plan_serve
from traderia.api.views import Assembler
from traderia.cli import api as api_cli
from traderia.cli import app as cli
from traderia.core.contracts.enums import XM_ORIGINS, DataOrigin, TradingMode
from traderia.core.ports import InMemorySecretStore
from traderia.core.provenance import EnvironmentKind, expected_xm_origin
from traderia.observability.logging import configure_logging, get_logger
from traderia.storage.db.environment import EnvironmentStartupRefusedError

pytestmark = pytest.mark.unit

runner = CliRunner()


NON_LOOPBACK = [
    "0.0.0.0",  # noqa: S104 - adresse refusée, objet du test
    "::",
    "[::]",
    "192.168.1.20",
    "10.0.0.5",
    "172.16.4.2",
    "169.254.10.1",
    "fe80::1",
    "::ffff:127.0.0.1",
    "example.com",
    "poste-proprietaire",
    "localhost",
    "LOCALHOST",
    "127.0.0.1.nip.io",
    "",
]


@pytest.mark.parametrize("host", NON_LOOPBACK)
def test_every_non_loopback_address_or_hostname_is_refused_unconditionally(host: str) -> None:
    for simulation in (False, True):
        with pytest.raises(ApiServeRefusedError, match="boucle locale seulement"):
            plan_serve(host=host, port=8765, simulation=simulation)


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "[::1]", "127.0.0.2"])
def test_loopback_addresses_are_accepted(host: str) -> None:
    assert plan_serve(host=host, port=8765, simulation=False).host == host


def test_no_option_opens_the_api_to_the_network() -> None:
    """Aucune option d'exposition avant l'authentification du jalon 4.7 (décision de la coordination, 2026-12-08)."""
    assert not {name for name in _serve_options() if "loopback" in name or "network" in name or "expose" in name}
    assert "allow_non_loopback" not in inspect.signature(plan_serve).parameters


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.20", "localhost", "poste-proprietaire"])  # noqa: S104
def test_cli_refuses_a_non_loopback_host_before_any_connection(
    host: str, monkeypatch: pytest.MonkeyPatch, recorder: Recorder
) -> None:
    def never(*_args: Any) -> None:
        raise AssertionError("connexion tentée malgré le refus")

    monkeypatch.setattr(api_cli, "connect", never)
    code, output = run("--host", host)
    assert code != 0
    assert "boucle locale seulement" in output
    assert not recorder.served


def test_the_removed_exposure_option_is_rejected_by_the_cli(recorder: Recorder) -> None:
    code, _ = run("--host", "0.0.0.0", "--allow-non-loopback")  # noqa: S104
    assert code != 0
    assert not recorder.served


@pytest.mark.parametrize("port", [0, 80, 1023, 65536])
def test_privileged_or_invalid_ports_are_refused(port: int) -> None:
    with pytest.raises(ApiServeRefusedError):
        plan_serve(host="127.0.0.1", port=port, simulation=False)


def test_origin_is_demo_by_default_simulated_on_request_and_never_real() -> None:
    plans = [plan_serve(host="127.0.0.1", port=8765, simulation=sim) for sim in (False, True)]
    assert all(p.role == "tia_ui" for p in plans)
    assert all(p.origin is not DataOrigin.XM_REAL for p in plans)
    default = plan_serve(host="127.0.0.1", port=8765, simulation=False)
    assert default.origin is expected_xm_origin(TradingMode.DEMO)
    assert plan_serve(host="127.0.0.1", port=8765, simulation=True).origin is (DataOrigin.SIMULATED)


def _serve_options() -> set[str]:
    group: Any = typer.main.get_command(cli.app)
    command = group.commands["api"].commands["serve"]
    return {name for param in command.params for name in param.opts}


def test_no_option_carries_a_secret_or_chooses_the_role_or_the_real_mode() -> None:
    names = _serve_options()
    assert {"--host", "--port", "--simulation"} <= names
    for name in names:
        lowered = name.lower()
        for word in ("password", "secret", "token", "key", "role", "user", "real", "dsn", "url"):
            assert word not in lowered, name


class Recorder:
    def __init__(self) -> None:
        self.origin: DataOrigin | None = None
        self.served = False


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> Recorder:
    rec = Recorder()

    def check_startup(_engine: Any, origin: DataOrigin) -> EnvironmentKind:
        rec.origin = origin
        return EnvironmentKind.SIMULATION if origin is DataOrigin.SIMULATED else EnvironmentKind.OPERATIONAL

    def run_server(_app: Any, _plan: Any) -> None:
        rec.served = True

    monkeypatch.setattr(api_cli, "connect", lambda *_args: object())
    monkeypatch.setattr(api_cli, "check_startup", check_startup)
    monkeypatch.setattr(api_cli, "check_role", lambda *_args: None)
    monkeypatch.setattr(api_cli, "run_server", run_server)
    return rec


def run(*args: str) -> tuple[int, str]:
    result = runner.invoke(cli.app, ["api", "serve", *args])
    return result.exit_code, result.output


def test_serve_checks_startup_with_the_demo_origin_by_default(recorder: Recorder) -> None:
    code, output = run()
    assert code == 0, output
    assert recorder.origin in XM_ORIGINS
    assert recorder.origin is not DataOrigin.XM_REAL
    assert recorder.served
    assert "127.0.0.1:8765" in output


def test_serve_checks_startup_with_the_simulated_origin_on_request(recorder: Recorder) -> None:
    code, _ = run("--simulation")
    assert code == 0
    assert recorder.origin is DataOrigin.SIMULATED


def test_serve_refuses_a_public_address_before_connecting(monkeypatch: pytest.MonkeyPatch, recorder: Recorder) -> None:
    def never(*_args: Any) -> None:
        raise AssertionError("connexion tentée malgré le refus")

    monkeypatch.setattr(api_cli, "connect", never)
    code, output = run("--host", "0.0.0.0")  # noqa: S104
    assert code == 1
    assert "Refus" in output
    assert not recorder.served


def test_serve_refuses_an_incompatible_base(monkeypatch: pytest.MonkeyPatch, recorder: Recorder) -> None:
    def refuse(_engine: Any, _origin: DataOrigin) -> EnvironmentKind:
        raise EnvironmentStartupRefusedError("démarrage refusé : source incompatible")

    monkeypatch.setattr(api_cli, "check_startup", refuse)
    code, output = run()
    assert code == 1
    assert "démarrage refusé" in output
    assert not recorder.served


def test_serve_refuses_another_role(monkeypatch: pytest.MonkeyPatch, recorder: Recorder) -> None:
    def wrong_role(*_args: Any) -> None:
        raise ApiServeRefusedError("connexion sous 'tia_exec' au lieu de 'tia_ui'")

    monkeypatch.setattr(api_cli, "check_role", wrong_role)
    code, _ = run()
    assert code == 1
    assert not recorder.served


def test_connect_reads_the_password_from_the_vault_and_masks_it_in_logs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    password = secrets.token_urlsafe(32)  # comme « traderia db role-secret »
    store = InMemorySecretStore({"db.tia-ui": password})
    captured: dict[str, Any] = {}
    stream = io.StringIO()
    monkeypatch.setattr(api_cli, "open_secret_store", lambda _kind, _dir: ("memory", store))
    monkeypatch.setattr(api_cli, "load_database_settings", lambda _path: object())

    def make_engine(_settings: Any, role: str, secrets: Any) -> object:
        captured["role"], captured["secrets"] = role, secrets
        return object()

    monkeypatch.setattr(api_cli, "make_engine", make_engine)
    monkeypatch.setattr(api_cli, "configure_logging", lambda **kw: configure_logging(stream=stream, **kw))
    plan = serve_rules.plan_serve(host="127.0.0.1", port=8765, simulation=True)
    api_cli.connect(plan, tmp_path / "database.yaml", "auto", tmp_path)
    assert captured["role"] == "tia_ui"
    get_logger("test").info("leak_attempt", note=f"the value is {password}")
    assert password not in stream.getvalue()
    assert "[REDACTED:registered]" in stream.getvalue()


REAL_CONNECT = api_cli.connect  # avant que la fixture ``recorder`` ne le remplace

WEAK_SECRETS = {
    "empty": "",
    "short": "S3cret!",
    "31 random characters": secrets.token_urlsafe(32)[:31],
    "long but repetitive": "ab" * 30,
    "long passphrase of few letters": "passwordpassword" * 3,
}


def _vault(monkeypatch: pytest.MonkeyPatch, password: str) -> dict[str, Any]:
    """Coffre en mémoire et moteur factice ; renvoie ce que ``make_engine`` a reçu."""
    store = InMemorySecretStore({"db.tia-ui": password})
    seen: dict[str, Any] = {}
    monkeypatch.setattr(api_cli, "open_secret_store", lambda _kind, _dir: ("memory", store))
    monkeypatch.setattr(api_cli, "load_database_settings", lambda _path: object())

    def make_engine(_settings: Any, role: str, _secrets: Any) -> object:
        seen["role"] = role
        return object()

    monkeypatch.setattr(api_cli, "make_engine", make_engine)
    return seen


@pytest.mark.parametrize("password", WEAK_SECRETS.values(), ids=WEAK_SECRETS.keys())
def test_connect_refuses_a_secret_that_was_not_generated(
    password: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen = _vault(monkeypatch, password)
    plan = serve_rules.plan_serve(host="127.0.0.1", port=8765, simulation=True)
    with pytest.raises(ApiServeRefusedError, match="trop faible") as refused:
        api_cli.connect(plan, tmp_path / "database.yaml", "auto", tmp_path)
    assert seen == {}  # aucun moteur, aucune connexion
    message = str(refused.value)
    assert "role-secret tia_ui" in message
    assert "secrets-init" not in message  # commande supprimée par #53 ; elle activait tous les rôles
    if password:
        assert password not in message


@pytest.mark.parametrize("_round", range(20))
def test_every_generated_secret_is_accepted(_round: int) -> None:
    serve_rules.check_secret_strength(secrets.token_urlsafe(32))


def test_serve_reports_a_weak_secret_without_listening(monkeypatch: pytest.MonkeyPatch, recorder: Recorder) -> None:
    _vault(monkeypatch, "S3cret!")
    monkeypatch.setattr(api_cli, "connect", REAL_CONNECT)
    code, output = run("--simulation")
    assert code != 0
    assert "trop faible" in output
    assert "S3cret!" not in output
    assert not recorder.served


class _LeakyDriverError(Exception):
    """Erreur de pilote dont le texte cite le secret (pire cas : une URL de connexion complète)."""


@pytest.mark.parametrize("stage", ["connect", "check_startup", "check_role"])
def test_a_database_error_quoting_the_secret_never_reaches_output_or_logs(
    stage: str, monkeypatch: pytest.MonkeyPatch, recorder: Recorder
) -> None:
    """Non-divulgation indépendante de la longueur et du filtre : ici le filtre des journaux ignore la valeur."""
    password = secrets.token_urlsafe(32)
    url = f"postgresql+psycopg://tia_ui:{password}@127.0.0.1:5434/traderia_dev"
    stream = io.StringIO()
    configure_logging(stream=stream, service="test-api-serve", level="DEBUG")

    def leaky(*_args: Any) -> object:
        raise OperationalError(f"connection to {url} failed", None, _LeakyDriverError(url))

    monkeypatch.setattr(api_cli, stage, leaky)
    code, output = run("--simulation")
    assert code != 0
    assert "base injoignable (OperationalError)" in output
    get_logger("test").info("after_failure")
    for text in (output, stream.getvalue()):
        assert password not in text
        assert "traderia_dev" not in text


# --- seuil de fraîcheur (H-UI-SNAPSHOT-STALE) ---------------------------------------------------------------------


def test_serve_applies_the_configured_snapshot_threshold(
    monkeypatch: pytest.MonkeyPatch, recorder: Recorder, tmp_path: Path
) -> None:
    seen: list[Any] = []
    real = Assembler

    def recording(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs.get("freshness"))
        return real(*args, **kwargs)

    monkeypatch.setattr(api_cli, "Assembler", recording)
    path = tmp_path / "freshness.yaml"
    path.write_text("snapshot_stale_after_seconds: 600\n", encoding="utf-8")
    code, output = run("--simulation", "--freshness", str(path))
    assert code == 0, output
    assert [item.snapshot_stale_after_seconds for item in seen] == [600]
    assert recorder.served


def test_serve_uses_the_shipped_threshold_by_default(monkeypatch: pytest.MonkeyPatch, recorder: Recorder) -> None:
    seen: list[Any] = []
    real = Assembler

    def recording(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs.get("freshness"))
        return real(*args, **kwargs)

    monkeypatch.setattr(api_cli, "Assembler", recording)
    code, output = run("--simulation")
    assert code == 0, output
    assert [item.snapshot_stale_after_seconds for item in seen] == [300]


def test_serve_refuses_an_invalid_threshold_before_connecting(
    monkeypatch: pytest.MonkeyPatch, recorder: Recorder, tmp_path: Path
) -> None:
    connected: list[bool] = []
    monkeypatch.setattr(api_cli, "connect", lambda *_args: connected.append(True))
    path = tmp_path / "freshness.yaml"
    path.write_text("snapshot_stale_after_seconds: 0\n", encoding="utf-8")
    code, output = run("--simulation", "--freshness", str(path))
    assert code != 0
    assert "snapshot_stale_after_seconds" in output
    assert connected == []
    assert not recorder.served
