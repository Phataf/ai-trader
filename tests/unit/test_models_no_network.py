"""Preuves de non-connexion de la passerelle de modèles, exécutées par la CI à chaque PR.

1. Le garde réseau (pytest-socket) est actif sur toute la suite : une connexion hors de la boucle locale fait échouer
   le test qui l'ouvre, y compris par le client HTTP de production ; aucun test ni la CI ne le désactive.
2. Une clé placée dans les variables d'environnement, sous les noms usuels du fournisseur, n'est ni lue ni envoyée :
   la seule voie de la clé est le coffre (``SecretStore``), et aucun SDK de fournisseur n'est installé.
3. Le budget à zéro livré refuse avant tout transport, alors qu'une clé est bien configurée dans le coffre : l'absence
   de clé ne sert pas de preuve.

Le garde a deux couches : pytest-socket bloque ``connect`` ; le garde complémentaire de ``tests/conftest.py`` bloque la
résolution de noms, ``connect_ex`` et ``sendto`` hors de la boucle locale, qui reste résolue et joignable.

La construction de la passerelle ne lit pas le coffre (``test_models_lazy_vault.py``) : les tests 2 et 3 couvrent donc
toute sa vie, de la construction à la réponse. Ces tests ne prouvent rien sur le poste de production ni chez le
fournisseur.
"""

from __future__ import annotations

import ast
import importlib.util
import os
import re
import socket
import tomllib
from collections.abc import Iterator, MutableMapping
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from pytest_socket import SocketConnectBlockedError

from tests.conftest import NetworkGuardError
from tests.unit.test_models_safeguards import HAIKU, KEY, MODELS, SONNET, Bench, ask, ok
from traderia.core.ports import InMemorySecretStore
from traderia.models_gateway.caps import load_authorization
from traderia.models_gateway.providers.http import default_client

pytestmark = pytest.mark.unit

ROOT = Path(__file__).parents[2]
THIS = Path(__file__).resolve()
GATEWAY = ROOT / "src" / "traderia" / "models_gateway"
# noms sous lesquels les outils du fournisseur cherchent une clé ou un jeton
ENV_NAMES = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")
ENV_VALUE = "valeur-factice-environnement-" + "y" * 16  # construite ici, jamais une clé réelle
ESCAPES = re.compile(r"enable_socket|socket_enabled|force-enable-socket|no:socket|allow_hosts\(")


class WatchedEnviron(MutableMapping[str, str]):
    """Environnement qui note toute lecture d'un nom surveillé et tout parcours complet."""

    def __init__(self, inner: MutableMapping[str, str]) -> None:
        self._inner = inner
        self.read: list[str] = []
        self.listed = 0

    def __getitem__(self, name: str) -> str:
        if name in ENV_NAMES:
            self.read.append(name)
        return self._inner[name]

    def __contains__(self, name: object) -> bool:
        if name in ENV_NAMES:
            self.read.append(str(name))
        return name in self._inner

    def __setitem__(self, name: str, value: str) -> None:
        self._inner[name] = value

    def __delitem__(self, name: str) -> None:
        del self._inner[name]

    def __iter__(self) -> Iterator[str]:
        self.listed += 1
        return iter(self._inner)

    def __len__(self) -> int:
        return len(self._inner)

    def copy(self) -> dict[str, str]:
        self.listed += 1
        return dict(self._inner)


@pytest.fixture
def env_key(monkeypatch: pytest.MonkeyPatch) -> WatchedEnviron:
    for name in ENV_NAMES:
        monkeypatch.setenv(name, ENV_VALUE)
    watched = WatchedEnviron(os.environ)
    monkeypatch.setattr(os, "environ", watched)
    return watched


def _no_transport(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    """Tout envoi HTTP, simulé ou réel, est noté puis refusé."""
    attempts: list[httpx.Request] = []

    def refuse(_client: httpx.Client, request: httpx.Request, **_: object) -> httpx.Response:
        attempts.append(request)
        raise AssertionError("aucun transport attendu")

    monkeypatch.setattr(httpx.Client, "send", refuse)
    return attempts


# --- 1. le garde réseau -----------------------------------------------------------------------------------------------


def test_the_network_guard_is_on_for_the_whole_suite(pytestconfig: pytest.Config) -> None:
    assert pytestconfig.getoption("--disable-socket") is True
    assert not pytestconfig.getoption("--force-enable-socket")
    assert sorted(str(pytestconfig.getoption("--allow-hosts")).split(",")) == ["127.0.0.1", "localhost"]
    addopts = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["pytest"]["ini_options"][
        "addopts"
    ].split()
    assert {"--disable-socket", "--allow-hosts=127.0.0.1,localhost"} <= set(addopts)
    assert "no:socket" not in addopts


# seule mention admise : le garde complémentaire respecte les mêmes échappatoires que pytest-socket
GUARD_ESCAPE = """        request.node.get_closest_marker("enable_socket") is not None
        or "socket_enabled" in request.fixturenames
        or request.config.getoption("--force-enable-socket")
"""


def _text(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    if path.resolve() == (ROOT / "tests" / "conftest.py").resolve():
        assert text.count(GUARD_ESCAPE) == 1
        text = text.replace(GUARD_ESCAPE, "")
    return text


def test_no_test_and_no_ci_job_switches_the_guard_off() -> None:
    sources = [p for p in (ROOT / "tests").rglob("*.py") if p.resolve() != THIS]
    sources += [ROOT / "pyproject.toml", *(ROOT / ".github" / "workflows").glob("*.yml")]
    offenders = [p.relative_to(ROOT).as_posix() for p in sources if ESCAPES.search(_text(p))]
    assert offenders == []


@pytest.mark.parametrize("address", [("192.0.2.1", 443), ("2001:db8::1", 443)], ids=["ipv4", "ipv6"])
def test_a_connection_outside_the_loopback_fails_the_test(address: tuple[str, int]) -> None:
    with pytest.raises(SocketConnectBlockedError):
        socket.create_connection(address, timeout=1)


def test_the_production_http_client_cannot_leave_the_host() -> None:
    # adresse de documentation (RFC 5737), littérale : aucune résolution de nom n'est tentée
    with default_client() as client, pytest.raises(SocketConnectBlockedError):
        client.post("https://192.0.2.1/v1/messages", json={})


@pytest.mark.parametrize("name", ["api.anthropic.com", "example.test"])
def test_a_name_outside_the_loopback_is_never_resolved(name: str) -> None:
    with pytest.raises(NetworkGuardError):
        socket.getaddrinfo(name, 443)
    with pytest.raises(NetworkGuardError):
        socket.gethostbyname(name)
    with pytest.raises(NetworkGuardError):
        socket.gethostbyname_ex(name)
    with pytest.raises(NetworkGuardError):
        socket.gethostbyaddr("192.0.2.1")  # résolution inverse : DNS


def test_the_production_client_stops_before_resolving_the_official_host() -> None:
    with default_client() as client, pytest.raises(NetworkGuardError):
        client.post("https://api.anthropic.com/v1/messages", json={})


def test_connect_ex_and_sendto_stay_on_the_loopback() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as tcp, pytest.raises(NetworkGuardError):
        tcp.connect_ex(("192.0.2.1", 443))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        with pytest.raises(NetworkGuardError):
            udp.sendto(b"x", ("192.0.2.1", 53))
        udp.bind(("127.0.0.1", 0))
        assert udp.sendto(b"x", udp.getsockname()) == 1


def test_the_loopback_stays_resolved_and_reachable_for_postgresql_and_the_guardian() -> None:
    for host in ("localhost", "127.0.0.1", "::1"):
        assert socket.getaddrinfo(host, 5432)
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        with socket.create_connection(("localhost", port), timeout=5):
            pass
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            assert probe.connect_ex(("127.0.0.1", port)) == 0


# --- 2. clé dans l'environnement --------------------------------------------------------------------------------------


def test_the_gateway_code_has_no_path_to_an_environment_key_or_a_provider_sdk() -> None:
    found: list[str] = []
    for path in sorted(GATEWAY.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Attribute) and node.attr in {"environ", "getenv", "environb"}:
                found.append(f"{path.name}:{node.attr}")
            elif isinstance(node, ast.Name) and node.id in {"environ", "getenv"}:
                found.append(f"{path.name}:{node.id}")
            elif isinstance(node, ast.Import | ast.ImportFrom):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
                found += [f"{path.name}:{n}" for n in names if n.split(".")[0] in {"os", "anthropic", "openai"}]
                found += [f"{path.name}:{n}" for n in names if n.startswith("google.genai")]
    assert found == []
    assert [n for n in ("anthropic", "openai") if importlib.util.find_spec(n) is not None] == []
    assert not re.search(r'^name = "(anthropic|openai|google-genai)"$', (ROOT / "uv.lock").read_text("utf-8"), re.M)


def test_an_environment_key_is_neither_read_nor_sent_only_the_vault_key_goes(env_key: WatchedEnviron) -> None:
    env_key.read.clear()
    env_key.listed = 0
    b = Bench(ok)  # montant fictif positif : la requête part vers un transport simulé
    assert b.secrets.asked == []
    assert b.gateway.complete(ask()).status == "OK"
    assert env_key.read == [] and env_key.listed == 0
    assert b.secrets.asked == ["models.anthropic"] * 2  # le coffre, seule voie : exists puis get, une seule fois
    assert len(b.sent) == 1 and b.sent[0].headers["x-api-key"] == KEY
    for request in b.sent:
        assert ENV_VALUE not in str(request.headers) and ENV_VALUE.encode() not in request.content
        assert ENV_VALUE not in str(request.url)


# --- 3. budget à zéro -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["NEWS_TRIAGE", "TRADE_DECISION", "RESEARCH"])
def test_the_zero_budget_refuses_before_the_vault_and_any_transport(
    role: str, env_key: WatchedEnviron, monkeypatch: pytest.MonkeyPatch
) -> None:
    zero = load_authorization(MODELS / "authorization.yaml").paid_daily_usd_authorized
    assert zero == Decimal(0)
    env_key.read.clear()
    b = Bench(ok, HAIKU, SONNET, authorized=zero)
    # une clé est configurée (lu sans passer par l'espion) : son absence ne prouverait rien
    assert InMemorySecretStore.exists(b.secrets, "models.anthropic")
    attempts = _no_transport(monkeypatch)
    response = b.gateway.complete(ask(role=role))
    assert response.status == "BUDGET_REFUSED"
    assert attempts == [] and b.sent == [] and b.spent == 0
    assert b.secrets.asked == [] and env_key.read == []
