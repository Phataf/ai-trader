"""Terminal perdu, ou coupé du serveur, pendant longtemps : le propriétaire le sait (``runtime.xm_watched_account``).

Aucune sortie ne part alors : seul le stop du courtier protège (ADR 0058). L'alerte se prouve par la boucle entière :
elle seule décide de ce qu'elle appelle, et une coupure d'Internet ne lui fait plus prouver le compte.

Vrais : la boucle, la connexion, la lecture attestée, le tri des erreurs, le courtier factice. Les autres étapes ne font
rien."""

from __future__ import annotations

from dataclasses import replace

import pytest
from structlog.testing import capture_logs

from tests.fake_broker_support import START
from tests.simulation_support import SESSION
from tests.unit import test_xm_loop as loop
from tests.unit.test_xm_connection import Bench
from traderia.control_service.xm_loop import BaseLostError, Ended, EndKind, Halt
from traderia.core.ports import FixedClock
from traderia.mt5.account_reads import AccountReads
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.session import ReconnectPendingError
from traderia.runtime.xm_failures import XmFailures
from traderia.runtime.xm_reading import AccountReader
from traderia.runtime.xm_watched_account import WatchedAccount

pytestmark = pytest.mark.unit

UNPROVEN = ("xm_connection.unproven", "critical")
BACK = ("xm_connection.proven_again", "warning")
UNPROVEN_SECONDS = 120  # écrites ici, jamais lues dans le module : un nombre changé là-bas doit rougir ici
AGAIN = 300


class Service:
    """Un passage toutes les ``loop.PASS`` secondes, sur la même horloge pour la boucle et la connexion."""

    def __init__(self) -> None:
        self.one = Bench()
        self.loop = loop.Bench()
        self.account = WatchedAccount(self.one.session, monotonic=self.one.time.monotonic)
        failures = XmFailures(account_ref=SESSION, lease_taken=lambda: False)
        reader = AccountReader(
            self.account,
            account_ref=SESSION,
            lease=lambda: 1,
            entries=lambda: (),
            clock=FixedClock(START),
            monotonic=self.one.time.monotonic,
            failures=failures,
        )

        def proven() -> bool:
            self.one.connection.prove()
            return True

        self.loop.steps.does = {
            "prove_account": lambda: failures.done("account", proven),
            "read_positions": lambda: failures.done("positions", lambda: reader.read() is not None),
            "watch_exits": self.account.watch,
        }

    def said(self, seconds: int) -> list[tuple[str, str]]:
        """Les lignes critiques, et la fin."""
        with capture_logs() as logs:
            for _ in range(0, seconds, loop.PASS):
                self.loop.run()
                self.one.time.now += loop.PASS
        lines = [(log["event"], log["log_level"]) for log in logs]
        return [line for line in lines if line[1] == "critical" or line == BACK]


@pytest.fixture
def service() -> Service:
    """Reprise finie : la boucle ne prouve plus le compte à chaque passage."""
    service = Service()
    assert service.said(10) == [] and "prove_account" not in service.loop.calls
    return service


def test_the_internet_cut_is_told_then_told_again_until_the_link_is_back(service: Service) -> None:
    service.one.broker.lose_server_link()
    assert service.said(UNPROVEN_SECONDS) == []
    assert "prove_account" not in service.loop.calls  # aucune reprise : c'est tout le sujet de cet essai
    assert service.said(loop.PASS) == [UNPROVEN]
    assert service.said(AGAIN) == [UNPROVEN]
    service.one.broker.restore_server_link()
    assert service.said(loop.PASS) == [BACK]
    assert service.said(2 * UNPROVEN_SECONDS) == []


def test_a_lost_terminal_is_told_then_told_again_until_the_account_is_proven(service: Service) -> None:
    service.one.broker.lose_terminal()
    service.one.broker.refuse_connections()
    assert service.said(UNPROVEN_SECONDS) == []
    assert service.said(loop.PASS) == [UNPROVEN]
    assert service.said(AGAIN) == [UNPROVEN]
    service.one.broker.refuse_connections(False)
    lines = service.said(1500)  # la pause des reconnexions finit d'abord
    assert lines[-1] == BACK and lines.count(BACK) == 1 and set(lines) <= {UNPROVEN, BACK}


def test_a_terminal_never_reached_since_the_start_is_told_too() -> None:
    """Rien n'est encore passé par ``WatchedAccount``. Seule la session, jamais prouvée, montre la perte."""
    service = Service()
    service.one.broker.refuse_connections()
    assert not service.account.link_proven
    assert service.said(UNPROVEN_SECONDS) == []
    assert service.said(loop.PASS) == [UNPROVEN]


def test_the_link_is_said_proven_or_not_to_whoever_asks(service: Service) -> None:
    """Ce que cette alerte compte est ce qu'une autre lit pour se taire : la même réponse, à la fin du même passage."""
    broker = service.one.broker
    told = [service.account.link_proven]
    for change in (broker.lose_server_link, broker.restore_server_link, broker.lose_terminal):
        change()
        assert service.said(loop.PASS) == []
        told.append(service.account.link_proven)
    assert told == [True, False, True, False]


def test_short_cuts_do_not_add_up(service: Service) -> None:
    for _ in range(3):
        service.one.broker.lose_server_link()
        assert service.said(UNPROVEN_SECONDS) == []
        service.one.broker.restore_server_link()
        assert service.said(loop.PASS) == []


def test_a_lost_base_is_not_told_as_a_cut_terminal(service: Service) -> None:
    """La perte de la base a sa propre alerte. Ici, rien n'interroge le terminal, et rien ne dit qu'il est coupé."""
    service.loop.steps.does["prove_lease"] = loop.raising(BaseLostError("base"))
    assert service.said(5 * UNPROVEN_SECONDS) == []
    assert len(service.loop.steps.outages) == 5 * UNPROVEN_SECONDS // loop.PASS


def test_a_cut_already_seen_goes_on_when_the_base_is_lost_too(service: Service) -> None:
    service.one.broker.lose_server_link()
    assert service.said(loop.PASS) == []
    service.loop.steps.does["prove_lease"] = loop.raising(BaseLostError("base"))
    assert service.said(UNPROVEN_SECONDS) == [UNPROVEN]


def test_another_account_keeps_its_own_line_alone(service: Service) -> None:
    service.one.shows(login=77)
    with capture_logs() as logs:
        ends = [service.loop.run().ended for _ in range(2)]  # la lecture le voit, puis la preuve du compte l'arrête
        for _ in range(3 * UNPROVEN_SECONDS):
            service.account.watch()
            service.one.time.now += 1
    assert ends == [None, Ended(kind=EndKind.HALTED, halt=Halt.OTHER_ACCOUNT)]
    told = [log["event"] for log in logs if log["log_level"] == "critical"]
    assert "xm_connection.unproven" not in told and "xm_connection.account_refused" in told


def test_watching_asks_the_terminal_nothing(service: Service, monkeypatch: pytest.MonkeyPatch) -> None:
    def asked(*_: object, **__: object) -> None:
        raise AssertionError("une question de plus au terminal")

    for name in ("terminal_info", "account_info", "positions", "open_orders"):
        monkeypatch.setattr(AccountReads, name, asked)
        monkeypatch.setattr(FakeBroker, name, asked)
    with pytest.raises(AssertionError):
        service.account.terminal_info()  # le relais passe bien par là
    service.account.watch()
    assert not service.account.link_proven  # une question sans réponse ne montre aucune liaison


def test_a_connection_without_the_server_link_is_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """Internet absent à la connexion : ce n'est pas un autre compte, et le service ne s'arrête pas pour cela."""
    bench = Bench()
    true = bench.broker.terminal_info
    with monkeypatch.context() as patch:
        patch.setattr(bench.broker, "terminal_info", lambda: replace(true(), connected=False))
        with pytest.raises(ReconnectPendingError):
            bench.connection.prove()
    assert bench.session.refused is None
    bench.time.now += 2
    bench.connection.prove()
    assert bench.session.session_epoch == 1
