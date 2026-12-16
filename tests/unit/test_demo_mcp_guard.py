"""Précondition des tests en démo : un serveur MCP de MetaTrader qui écoute fait échouer la session (prérequis de la
coordination du 2026-12-07). Aucun terminal : un serveur local éphémère tient lieu de port ouvert."""

from __future__ import annotations

import errno
import socket

import pytest

from tests.demo import conftest as demo

pytestmark = pytest.mark.unit


def test_mcp_ports_are_detected_when_something_listens(monkeypatch: pytest.MonkeyPatch) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        monkeypatch.setattr(demo, "MT5_MCP_PORTS", (port,))
        assert demo.listening_mcp_ports() == (port,)
    assert demo.listening_mcp_ports() == ()  # fermé : rien n'écoute plus


def _answer(monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    monkeypatch.setattr(socket.socket, "connect_ex", lambda self, address: code)


@pytest.mark.parametrize("code", [errno.ECONNREFUSED, 10061])
def test_a_refused_connection_lets_the_demo_tests_run(monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    _answer(monkeypatch, code)
    assert demo.listening_mcp_ports() == ()
    demo.require_mcp_servers_off()


def test_a_listening_server_fails_the_demo_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    _answer(monkeypatch, 0)
    with pytest.raises(pytest.fail.Exception, match="serveur MCP de MetaTrader actif"):
        demo.require_mcp_servers_off()


@pytest.mark.parametrize("code", [errno.EAGAIN, errno.EWOULDBLOCK, errno.ETIMEDOUT, 10035, 10060, errno.EHOSTUNREACH])
def test_a_timeout_or_any_other_answer_fails_the_demo_tests(monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    """Un délai dépassé n'est jamais un port fermé : la garde échoue au lieu de laisser passer."""
    _answer(monkeypatch, code)
    with pytest.raises(pytest.fail.Exception, match="illisible"):
        demo.require_mcp_servers_off()


def test_the_guard_waits_long_enough_for_a_windows_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sous Windows, le refus d'un port local fermé arrive vers 2 s ; 0,5 s le prenait pour un délai dépassé."""
    timeouts: list[float | None] = []

    def connect_ex(self: socket.socket, address: object) -> int:
        timeouts.append(self.gettimeout())
        return errno.ECONNREFUSED

    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    demo.require_mcp_servers_off()
    assert timeouts == [3.0, 3.0]


def test_the_probed_ports_are_unchanged() -> None:
    assert demo.MT5_MCP_PORTS == (22345, 22346)
