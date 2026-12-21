"""Derniers documents signés du registre, un par identifiant (PR-A1, ADR 0044) : ``last_signed_entries``.

Même règle que ``last_signed`` : la plus haute version ayant pris effet, même expirée et marquée comme telle, jamais
avant ``valid_from``. Une seule lecture du registre, dans l'ordre des identifiants. Elle sert au registre d'un compte,
jamais au chemin d'une entrée, qui ne lit que ``active``.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests.factories import NOW, mandate
from tests.pg_support import Streams
from traderia.control.registry import mandate_registry
from traderia.core.contracts import Mandate, RiskLimits
from traderia.core.signing import seal
from traderia.storage.chained_log import ChainIntegrityError

pytestmark = pytest.mark.unit

OWNER = Ed25519PrivateKey.generate()
KEYS = {"owner-2026": OWNER.public_key()}
DAY = timedelta(hours=24)


def v(version: int, **over: Any) -> Mandate:
    base: dict[str, Any] = {"version": version, "supersedes_version": version - 1 if version > 1 else None}
    base.update(over)
    return mandate(**base)


def register(registry: Any, doc: Mandate, now: datetime = NOW) -> None:
    registry.register(seal(doc, OWNER, "owner-2026", NOW - timedelta(hours=1)), KEYS, now=now)


def _same_as_last_signed(registry: Any, doc_ids: list[str], at: datetime) -> None:
    expected = [found for doc_id in doc_ids if (found := registry.last_signed(doc_id, at)) is not None]
    assert registry.last_signed_entries(at) == expected


def test_nothing_before_any_registration(streams: Streams) -> None:
    assert mandate_registry(streams("registry-m")).last_signed_entries(NOW) == []


@pytest.mark.parametrize(
    "at",
    [
        NOW - timedelta(hours=1),  # avant la prise d'effet
        NOW,
        NOW + timedelta(days=2),
        NOW + timedelta(days=3),  # échéance de m1 : toujours là, marqué expiré
        NOW + timedelta(days=4),
    ],
    ids=["before", "effective", "valid", "expiry", "expired"],
)
def test_last_signed_entries_follow_last_signed_one_per_document_in_id_order(streams: Streams, at: datetime) -> None:
    reg = mandate_registry(streams("registry-m"))
    register(reg, v(1, mandate_id="m2-demo", account_refs=("xm-demo-b",)))
    register(reg, v(1, valid_until=NOW + timedelta(days=3)), now=NOW + timedelta(minutes=1))
    _same_as_last_signed(reg, ["m1-demo", "m2-demo"], at)


def test_an_expired_document_stays_marked_expired(streams: Streams) -> None:
    reg = mandate_registry(streams("registry-m"))
    register(reg, v(1, valid_until=NOW + timedelta(days=3)))
    [found] = reg.last_signed_entries(NOW + timedelta(days=4))
    assert found.expired is True
    assert found.document.mandate_id == "m1-demo"


def test_the_highest_effective_version_is_the_one_kept(streams: Streams) -> None:
    reg = mandate_registry(streams("registry-m"))
    register(reg, v(1))
    register(reg, v(2, limits=RiskLimits(risk_per_trade=Decimal("0.01"))), now=NOW + timedelta(hours=1))
    [found] = reg.last_signed_entries(NOW + timedelta(hours=2))
    assert found.document.version == 2 and found.expired is False


def test_a_tampered_registry_fails_closed(tmp_path: Path) -> None:
    path = tmp_path / "m.jsonl"
    reg = mandate_registry(path)
    register(reg, v(1))
    path.write_text(path.read_text(encoding="utf-8").replace('"version":1', '"version":7'), encoding="utf-8")
    with pytest.raises(ChainIntegrityError):
        reg.last_signed_entries(NOW + DAY)
