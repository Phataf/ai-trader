"""Entrées en vigueur du registre des mandats (service de contrôle, PR-A1) : le document **et** l'empreinte de son
enveloppe, lus ensemble dans une seule lecture du registre.

La racine de composition ne recopie pas la règle de prise d'effet : elle lit ``in_force_entries`` et
``active_entry``, qui suivent exactement ``in_force`` et ``active``. Ces deux lectures restent inchangées.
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
from traderia.control.registry import RegistryEntry, mandate_registry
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


def register(registry: Any, doc: Mandate, now: datetime = NOW) -> RegistryEntry[Mandate]:
    entry: RegistryEntry[Mandate] = registry.register(
        seal(doc, OWNER, "owner-2026", NOW - timedelta(hours=1)), KEYS, now=now
    )
    return entry


def _same_as_active(registry: Any, doc_id: str, at: datetime) -> None:
    entry = registry.active_entry(doc_id, at)
    assert (entry.document if entry is not None else None) == registry.active(doc_id, at)


def test_the_active_entry_is_the_active_document_with_its_envelope_hash(streams: Streams) -> None:
    reg = mandate_registry(streams("registry-m"))
    registered = register(reg, v(1))
    entry = reg.active_entry("m1-demo", NOW)
    assert entry is not None
    assert entry.document == reg.active("m1-demo", NOW)
    assert entry.envelope_sha256 == registered.envelope_sha256
    assert entry.version == 1


def test_a_new_version_replaces_the_active_entry(streams: Streams) -> None:
    reg = mandate_registry(streams("registry-m"))
    register(reg, v(1))
    second = register(reg, v(2, limits=RiskLimits(risk_per_trade=Decimal("0.01"))), now=NOW + timedelta(hours=1))
    entry = reg.active_entry("m1-demo", NOW + timedelta(hours=2))
    assert entry is not None and entry.version == 2
    assert entry.envelope_sha256 == second.envelope_sha256


@pytest.mark.parametrize(
    "at",
    [
        NOW - timedelta(hours=1),  # avant la prise d'effet
        NOW,
        NOW + timedelta(days=2),
        NOW + timedelta(days=3),  # échéance : aucun document, aucun repli
        NOW + timedelta(days=4),
    ],
    ids=["before", "effective", "valid", "expiry", "expired"],
)
def test_the_active_entry_follows_active_at_every_instant(streams: Streams, at: datetime) -> None:
    reg = mandate_registry(streams("registry-m"))
    register(reg, v(1, valid_until=NOW + timedelta(days=3)))
    _same_as_active(reg, "m1-demo", at)
    _same_as_active(reg, "unknown", at)


def test_no_entry_before_any_registration(streams: Streams) -> None:
    reg = mandate_registry(streams("registry-m"))
    assert reg.active_entry("m1-demo", NOW) is None
    assert reg.in_force_entries(NOW) == []


def test_in_force_entries_follow_in_force_one_per_document_in_id_order(streams: Streams) -> None:
    reg = mandate_registry(streams("registry-m"))
    register(reg, v(1, mandate_id="m2-demo", account_refs=("xm-demo-b",)))
    register(reg, v(1, valid_until=NOW + timedelta(days=3)), now=NOW + timedelta(minutes=1))
    for at in (NOW + timedelta(hours=1), NOW + timedelta(days=4)):
        entries = reg.in_force_entries(at)
        assert [e.document for e in entries] == reg.in_force(at)
        assert all(e.envelope_sha256 for e in entries)
    assert [e.doc_id for e in reg.in_force_entries(NOW + timedelta(hours=1))] == ["m1-demo", "m2-demo"]
    assert [e.doc_id for e in reg.in_force_entries(NOW + timedelta(days=4))] == ["m2-demo"]


def test_a_tampered_registry_fails_closed_on_every_entry_reading(tmp_path: Path) -> None:
    path = tmp_path / "m.jsonl"
    reg = mandate_registry(path)
    register(reg, v(1))
    path.write_text(path.read_text(encoding="utf-8").replace('"version":1', '"version":7'), encoding="utf-8")
    with pytest.raises(ChainIntegrityError):
        reg.active_entry("m1-demo", NOW + DAY)
    with pytest.raises(ChainIntegrityError):
        reg.in_force_entries(NOW + DAY)
