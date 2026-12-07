"""Garde statique : les tests en démo du connecteur ne vérifient ni n'envoient jamais d'ordre, ne lisent jamais la
configuration réelle et n'activent jamais le trading."""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

DEMO_DIR = Path(__file__).resolve().parents[1] / "demo"
FORBIDDEN = (".send(", ".check(", "order_send", "order_check", "trading_enabled=True", "config/real", "config\real")


def test_demo_tests_never_check_nor_send_orders() -> None:
    files = sorted(DEMO_DIR.glob("test_*.py"))
    assert files, "tests en démo introuvables"
    for path in files:
        text = path.read_text(encoding="utf-8")
        code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        body = code.split('"""', 2)[-1]  # le docstring du module peut nommer ce qui est interdit
        for token in FORBIDDEN:
            assert token not in body, f"{path.name} : {token!r} interdit dans un test de connexion"
