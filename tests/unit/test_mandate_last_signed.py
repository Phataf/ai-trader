"""Last signed mandate, even expired: it counts the existing positions, it never opens an entry (owner's decision).

``DocumentRegistry.active`` keeps returning ``None`` once a mandate has expired, so every entry stays refused
(``check_mandate_in_force``). ``last_signed`` returns the highest version that has taken effect, even expired, marked
as such, so that the positions opened under it are still counted against it. It reads the registry exactly as
``active`` does (same chained read, same failure on a tampered log), it never falls back to an older version, and no
module of the entry path calls it: neither the judge nor the emission path. Its one reader outside the registry is
``control_service.mandate_facts``, which builds the register's facts (the decision applies there).
"""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests.factories import NOW, mandate
from tests.pg_support import Streams
from traderia.control.registry import LastSigned, mandate_registry
from traderia.control.risk.rules import check_mandate_in_force
from traderia.core.contracts import Mandate, SignedEnvelope
from traderia.core.signing import seal
from traderia.storage.chained_log import ChainIntegrityError

OWNER = Ed25519PrivateKey.generate()
KEYS = {"owner-2026": OWNER.public_key()}
ID = "m1-demo"
SRC = Path(__file__).resolve().parents[2] / "src" / "traderia"
ENTRY_PATH = (
    "agent",
    "strategies",
    "lab",
    "runtime",
    "mt5",
    "control_service/judge.py",
    "control_service/gathering.py",
    "control_service/unsettled.py",
    "control_service/startup.py",
    "control/risk",
    "control/compliance",
    "control/issuance.py",
    "control/commands.py",
)


def signed(doc: Mandate) -> SignedEnvelope:
    return seal(doc, OWNER, "owner-2026", NOW - timedelta(hours=1))


def register(registry: Any, doc: Mandate, now: Any = NOW) -> Any:
    return registry.register(signed(doc), KEYS, now=now)


def v(version: int, **over: Any) -> Mandate:
    base: dict[str, Any] = {"version": version, "supersedes_version": version - 1 if version > 1 else None}
    base.update(over)
    return mandate(**base)


def test_an_expired_mandate_is_not_active_but_is_the_last_signed_one(streams: Streams) -> None:
    reg = mandate_registry(streams("registry-m"))
    register(reg, v(1, valid_until=NOW + timedelta(days=3)))
    at = NOW + timedelta(days=3)
    assert reg.active(ID, at) is None
    last = reg.last_signed(ID, at)
    assert last is not None
    assert last.document.version == 1 and last.expired


def test_while_in_force_the_last_signed_mandate_is_the_active_one_and_not_expired(streams: Streams) -> None:
    reg = mandate_registry(streams("registry-m"))
    register(reg, v(1, valid_until=NOW + timedelta(days=3)))
    at = NOW + timedelta(days=2)
    assert reg.last_signed(ID, at) == LastSigned(document=reg.active(ID, at), expired=False)


def test_an_expired_mandate_never_passes_the_entry_check(streams: Streams) -> None:
    reg = mandate_registry(streams("registry-m"))
    register(reg, v(1, valid_until=NOW + timedelta(days=3)))
    at = NOW + timedelta(days=4)
    last = reg.last_signed(ID, at)
    assert last is not None
    assert not check_mandate_in_force(mandate=last.document, now=at).passed


def test_a_version_not_yet_in_effect_is_not_returned(streams: Streams) -> None:
    reg = mandate_registry(streams("registry-m"))
    register(reg, v(1))
    register(reg, v(2, valid_from=NOW + timedelta(days=5)), now=NOW + timedelta(hours=1))
    last = reg.last_signed(ID, NOW + timedelta(days=2))
    assert last is not None and last.document.version == 1


def test_no_fallback_to_an_older_version_still_valid(streams: Streams) -> None:
    reg = mandate_registry(streams("registry-m"))
    register(reg, v(1, valid_until=NOW + timedelta(days=30)))
    register(reg, v(2, valid_until=NOW + timedelta(days=3)), now=NOW + timedelta(hours=1))
    at = NOW + timedelta(days=4)
    assert reg.active(ID, at) is None
    last = reg.last_signed(ID, at)
    assert last is not None
    assert last.document.version == 2 and last.expired


def test_nothing_before_the_first_mandate_takes_effect(streams: Streams) -> None:
    reg = mandate_registry(streams("registry-m"))
    assert reg.last_signed(ID, NOW) is None
    register(reg, v(1, valid_from=NOW + timedelta(days=2)))
    assert reg.last_signed(ID, NOW + timedelta(days=1)) is None
    assert reg.last_signed("other", NOW + timedelta(days=3)) is None


def test_the_same_answer_after_a_restart(streams: Streams) -> None:
    path = streams("registry-m")
    register(mandate_registry(path), v(1, valid_until=NOW + timedelta(days=3)))
    restarted = mandate_registry(path)
    last = restarted.last_signed(ID, NOW + timedelta(days=5))
    assert last is not None and last.document.version == 1 and last.expired


def test_a_tampered_registry_fails_closed_never_none(tmp_path: Path) -> None:
    path = tmp_path / "m.jsonl"
    reg = mandate_registry(path)
    register(reg, v(1, valid_until=NOW + timedelta(days=3)))
    path.write_text(path.read_text(encoding="utf-8").replace('"version":1', '"version":7'), encoding="utf-8")
    with pytest.raises(ChainIntegrityError):
        reg.last_signed(ID, NOW + timedelta(days=4))
    with pytest.raises(ChainIntegrityError):
        reg.active(ID, NOW + timedelta(days=1))


def _callers() -> list[str]:
    return sorted(
        path.relative_to(SRC).as_posix()
        for path in SRC.rglob("*.py")
        if re.search(r"\blast_signed\b", path.read_text(encoding="utf-8"))
    )


def test_no_module_of_the_entry_path_calls_last_signed() -> None:
    assert [c for c in _callers() if c.startswith(ENTRY_PATH)] == []


def test_today_only_the_registry_and_the_register_facts_name_last_signed() -> None:
    assert _callers() == ["control/registry.py", "control_service/mandate_facts.py"]
