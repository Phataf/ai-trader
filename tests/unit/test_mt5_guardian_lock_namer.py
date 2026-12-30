"""Fournisseur ``lock_seen`` de la boucle du gardien (ADR 0051, point 2) : les couples bruts que le journal de l'arrêt
d'urgence a gardés, rapprochés du verrou du disque. Le journal est ici un faux : son écrivain n'est pas encore écrit."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.unit.test_mt5_guardian_protocol_2 import LOGIN, write_lock_text
from traderia.core.contracts import LockSeen
from traderia.mt5 import guardian_bridge as bridge

pytestmark = pytest.mark.unit


@dataclass(frozen=True)
class Stamp:
    origin_text: str
    since_text: str
    command_id: str = "stop-1"


def journal(**by_account: Iterable[Stamp]) -> Callable[[str], Iterable[Stamp]]:
    return lambda account_ref: by_account.get(account_ref, ())


def locked(folder: Path) -> tuple[bridge.GuardianFiles, Stamp]:
    """Un verrou sur le disque et la trace que le journal en garderait, texte pour texte."""
    folder.mkdir(exist_ok=True)
    files = bridge.GuardianFiles(folder, LOGIN)
    document = write_lock_text(files)
    return files, Stamp(document["origin"], document["since_utc"])


def test_the_lock_on_disk_is_named_when_the_journal_kept_its_two_texts(tmp_path: Path) -> None:
    files, stamp = locked(tmp_path)
    seen = bridge.lock_namer({"a": files}, journal(a=[stamp]))("a")
    assert seen == LockSeen(origin=stamp.origin_text, since_utc=stamp.since_text)


@pytest.mark.parametrize("kept", [[], [Stamp("OWNER_CLI", "2026-12-21T12:00:01Z")]], ids=["nothing", "another-lock"])
def test_a_lock_the_journal_does_not_know_is_not_named(tmp_path: Path, kept: list[Stamp]) -> None:
    files, _ = locked(tmp_path)
    assert bridge.lock_namer({"a": files}, journal(a=kept))("a") is None


def test_the_same_stop_journaled_twice_still_names_the_lock(tmp_path: Path) -> None:
    files, stamp = locked(tmp_path)
    assert bridge.lock_namer({"a": files}, journal(a=[stamp, stamp]))("a") is not None


def test_two_stops_with_the_same_texts_are_ambiguous_and_name_nothing(tmp_path: Path) -> None:
    """Jamais résolu par une supposition : sans désignation, le gardien garde son verrou (sens sûr)."""
    files, stamp = locked(tmp_path)
    other = Stamp(stamp.origin_text, stamp.since_text, "stop-2")
    assert bridge.lock_namer({"a": files}, journal(a=[stamp, other]))("a") is None


def test_the_stamps_of_an_account_never_name_the_lock_of_another(tmp_path: Path) -> None:
    files_a, stamp = locked(tmp_path / "a")
    files_b, _ = locked(tmp_path / "b")
    namer = bridge.lock_namer({"a": files_a, "b": files_b}, journal(b=[stamp]))
    assert namer("a") is None and namer("b") is not None


def test_the_journal_is_read_again_at_every_call(tmp_path: Path) -> None:
    """Source durable : rien n'est gardé en mémoire du processus."""
    files, stamp = locked(tmp_path)
    kept: list[Stamp] = []
    namer = bridge.lock_namer({"a": files}, lambda _account: tuple(kept))
    assert namer("a") is None
    kept.append(stamp)
    assert namer("a") is not None
