"""Précondition des tests en démo : un serveur MCP de MetaTrader qui écoute fait échouer la session (prérequis de la
coordination du 2026-12-07). Aucun terminal : un serveur local éphémère tient lieu de port ouvert."""

from __future__ import annotations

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
