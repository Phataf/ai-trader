"""Comptes attendus par le service de contrôle : le fichier du connecteur, toute entrée invalide arrête le démarrage."""

from __future__ import annotations

import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from structlog.testing import capture_logs

from traderia.config import accounts as config_accounts
from traderia.config.accounts import ExpectedAccounts, load_expected_accounts
from traderia.config.loading import ConfigError
from traderia.control_service.startup import UnexpectedAccountError, expected_accounts
from traderia.mt5 import accounts as connector_accounts

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "config" / "demo" / "accounts.example.yaml"
LOGIN, SERVER = 98765432, "Fictitious-Demo-7"


def entry(letter: str = "a", **over: Any) -> dict[str, Any]:
    ref = f"xm-demo-{letter}"
    base: dict[str, Any] = {
        "account_ref": ref,
        "mode": "DEMO",
        "approach": "DETERMINISTIC",
        "login": LOGIN + ord(letter),
        "server": SERVER,
        "terminal_path": r"C:\t\terminal64.exe",
        "account_type": "STANDARD",
        "expected_currency": "USD",
        "expected_leverage": 1000,
        "secret_ref": f"{ref}.password",
    }
    return {**base, **over}


def write(tmp_path: Path, *entries: Any) -> Path:
    path = tmp_path / "accounts.yaml"
    path.write_text(yaml.safe_dump({"accounts": list(entries)}), encoding="utf-8")
    return path


def test_the_filled_accounts_are_expected_and_the_templates_are_named(tmp_path: Path) -> None:
    path = write(tmp_path, entry("a"), entry("b"), entry("c", login=0, server=""))
    assert load_expected_accounts(path) == ExpectedAccounts(
        refs=frozenset({"xm-demo-a", "xm-demo-b"}), templates=("xm-demo-c",)
    )


def test_the_result_holds_neither_login_nor_server(tmp_path: Path) -> None:
    shown = repr(load_expected_accounts(write(tmp_path, entry("a"), entry("c", login=0, server=""))))
    assert str(LOGIN) not in shown and str(LOGIN + ord("a")) not in shown and SERVER not in shown


INVALID: list[tuple[str, list[Any]]] = [
    ("not demo", [entry("a"), entry("b", mode="REAL")]),
    ("no mode", [entry("a"), {k: v for k, v in entry("b").items() if k != "mode"}]),
    ("real reference", [entry("a"), entry("b", account_ref="xm-real-b", secret_ref="xm-real-b.password")]),
    ("unknown key", [entry("a"), entry("b", inactive=True)]),
    ("missing key", [entry("a"), {k: v for k, v in entry("b").items() if k != "secret_ref"}]),
    ("same reference twice", [entry("a"), entry("a", login=LOGIN)]),
    ("same account under two names", [entry("a"), entry("b", login=LOGIN + ord("a"))]),
    ("login without server", [entry("a"), entry("b", server="")]),
    ("blank server", [entry("a"), entry("b", server="   ")]),
    ("server without login", [entry("a"), entry("b", login=0)]),
    ("negative login", [entry("a"), entry("b", login=-1)]),
    ("not a mapping", [entry("a"), SERVER]),
]


@pytest.mark.parametrize(("entries"), [e for _, e in INVALID], ids=[name for name, _ in INVALID])
def test_one_invalid_entry_stops_the_startup(tmp_path: Path, entries: list[Any]) -> None:
    with pytest.raises(ConfigError) as caught:
        load_expected_accounts(write(tmp_path, *entries))
    quoted_nowhere(caught.value)


def quoted_nowhere(error: BaseException) -> None:
    """Ni le message, ni la trace complète, causes comprises, ne citent le contenu du fichier."""
    shown = "".join(traceback.format_exception(error))
    for content in (SERVER, str(LOGIN), str(LOGIN + ord("a")), str(LOGIN + ord("b")), "terminal64", "xm-real"):
        assert content not in shown


@pytest.mark.parametrize(
    "text",
    [
        "",
        "accounts: 3",
        "accounts: []",
        "accounts:",
        f"other: {SERVER}",
        f"accounts: [{SERVER}",
        f"{SERVER}: 1\n{SERVER}: 2",
    ],
)
def test_an_unusable_file_stops_the_startup(tmp_path: Path, text: str) -> None:
    path = tmp_path / "accounts.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError) as caught:
        load_expected_accounts(path)
    quoted_nowhere(caught.value)


def test_a_missing_or_unreadable_file_stops_the_startup(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_expected_accounts(tmp_path / "absent.yaml")
    (tmp_path / "binary.yaml").write_bytes(b"\xff\xfe\x00accounts")
    with pytest.raises(ConfigError):
        load_expected_accounts(tmp_path / "binary.yaml")


def test_templates_alone_are_no_account(tmp_path: Path) -> None:
    for path in (write(tmp_path, entry("c", login=0, server="")), EXAMPLE):
        with pytest.raises(ConfigError, match="aucun compte"):
            load_expected_accounts(path)


def test_both_processes_share_one_definition_of_an_entry() -> None:
    assert connector_accounts.DemoAccountConfig is config_accounts.DemoAccountConfig
    assert connector_accounts.load_demo_accounts is config_accounts.load_demo_accounts


# --- au démarrage du service ----------------------------------------------------------------------------------------


def test_the_startup_names_the_templates_it_does_not_count(tmp_path: Path) -> None:
    path = write(tmp_path, entry("a"), entry("b"), entry("c", login=0, server=""))
    with capture_logs() as logs:
        expected_accounts(path)
    assert [(e["event"], e["log_level"], e.get("accounts")) for e in logs] == [
        ("control_service_accounts_expected", "info", ["xm-demo-a", "xm-demo-b"]),
        ("control_service_accounts_not_filled", "warning", ["xm-demo-c"]),
    ]


def test_without_a_template_there_is_no_warning(tmp_path: Path) -> None:
    with capture_logs() as logs:
        expected_accounts(write(tmp_path, entry("a")))
    assert [e["event"] for e in logs] == ["control_service_accounts_expected"]


def test_the_other_accounts_are_all_the_expected_ones_but_the_judged_one(tmp_path: Path) -> None:
    accounts = expected_accounts(write(tmp_path, entry("a"), entry("b"), entry("c", login=0, server="")))
    assert accounts.others("xm-demo-a") == {"xm-demo-b"}
    unknown: list[Callable[[], object]] = [
        lambda: accounts.others("xm-demo-c"),  # modèle non rempli : ce n'est pas encore un compte
        lambda: accounts.others("xm-demo-z"),
    ]
    for call in unknown:
        with pytest.raises(UnexpectedAccountError):
            call()


def test_expected_accounts_cannot_be_built_empty() -> None:
    with pytest.raises(ValueError, match="aucun compte"):
        ExpectedAccounts(refs=frozenset(), templates=())
