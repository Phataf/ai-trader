"""Le refus de démarrer ne montre jamais l'adresse de la base : message, trace, journal, écran (ADR 0058, § 3).

Le texte d'une erreur de connexion cite le serveur, le port et le nom de la base. Le service n'en garde que le type. La
lecture et l'ouverture sont les vraies ; seul le moteur est un double, qui échoue à chaque connexion.
"""

from __future__ import annotations

import logging
import traceback
from collections.abc import Callable
from decimal import Decimal
from typing import Final, NoReturn, cast

import pytest
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError
from structlog.testing import capture_logs

from tests.fake_broker_support import START
from tests.simulation_support import session_account
from traderia.control.xm_development import XmDevelopmentError
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.mt5.account_reads import AccountReads
from traderia.mt5.fake_broker import FakeAccount, FakeBroker
from traderia.runtime.xm_scope import open_development, read_database
from traderia.storage.db.disposable import DisposableFacts

pytestmark = pytest.mark.unit

ACCOUNT = session_account()
ADDRESS: Final = ("base-privee.example.invalid", "192.0.2.17", "65001", "traderia_privee")
TOLD: Final = 'connection to server at "{}" ({}), port {} failed: database "{}" does not exist'.format(*ADDRESS)
READ: Final = {
    place: DisposableFacts(database="traderia_test_0123456789", role=role, kind=EnvironmentKind.SIMULATION)
    for place, role in (("control", "tia_control"), ("execution", "tia_exec"))
}

failing = pytest.mark.parametrize(
    "error",
    [
        pytest.param(lambda: OperationalError("SELECT 1", {}, OSError(TOLD)), id="driver"),
        pytest.param(lambda: ConnectionRefusedError(TOLD), id="system"),
        pytest.param(lambda: KeyError(TOLD), id="setting"),
    ],
)


class Unreachable:
    """Tient lieu de moteur : aucune connexion ne s'ouvre, et l'erreur cite l'adresse."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    def connect(self) -> NoReturn:
        raise self.error


def unread(error: Exception) -> DisposableFacts | None:
    assert shown(str(error)) == [*ADDRESS]  # sinon l'essai ne prouve rien
    return read_database(cast(Engine, Unreachable(error)))


def shown(text: str) -> list[str]:
    return [part for part in ADDRESS if part in text]


@failing
def test_an_unread_database_leaves_only_the_type_of_the_error(
    error: Callable[[], Exception], capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with capture_logs() as logs:
        assert unread(error()) is None
    kind = type(error()).__name__
    assert logs == [{"event": "runtime.xm_base_unread", "error_type": kind, "log_level": "critical"}]
    assert capsys.readouterr() == ("", "")  # rien non plus à l'écran
    assert caplog.records == []  # ni dans le journal ordinaire de Python


@failing
@pytest.mark.parametrize("unreadable", [("control",), ("execution",), ("control", "execution")])
def test_the_refusal_at_the_start_never_shows_the_address(
    error: Callable[[], Exception], unreadable: tuple[str, ...]
) -> None:
    account = FakeAccount(login=ACCOUNT.login, server=ACCOUNT.server, balance=Decimal(100))
    broker = FakeBroker(clock=FixedClock(START), account=account, symbols=())
    reads = AccountReads(broker, account=ACCOUNT, session_epoch=lambda: 1)
    with capture_logs() as logs:
        told = {place: unread(error()) if place in unreadable else READ[place] for place in READ}
        with pytest.raises(XmDevelopmentError) as refused:
            open_development(
                orders=broker, reads=reads, control=told["control"], execution=told["execution"], account=ACCOUNT
            )
    assert refused.value.refusals == ("base illisible",)
    assert [log["event"] for log in logs] == ["runtime.xm_base_unread"] * len(unreadable)
    trace = "".join(traceback.format_exception(refused.value))  # l'erreur d'origine y paraîtrait, si elle suivait
    assert [shown(text) for text in (str(refused.value), repr(refused.value), trace, repr(logs))] == [[], [], [], []]
