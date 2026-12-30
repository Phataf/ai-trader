"""Lecture brute du verrou du gardien (ADR 0051) : le verrou validé et les deux textes du disque, tels qu'écrits.

Le chantier du journal de l'arrêt d'urgence garde ces deux textes octet pour octet ; le pont les compare ensuite au
texte du fichier (``named_lock``). Cette lecture ne change ni ``read_lock`` ni le contrat du verrou, ne modifie aucun
fichier et se tait dans le doute : sans textes sûrs, le verrou ne sera jamais reconnu (sens sûr).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.unit.test_mt5_guardian_protocol_2 import LOGIN, example, write_lock_text
from traderia.core.contracts import LockSeen
from traderia.core.contracts.enums import KillSwitchLevel
from traderia.mt5 import guardian_bridge as bridge
from traderia.mt5.guardian_bridge import GuardianFileError, GuardianFiles

pytestmark = pytest.mark.unit


def test_the_lock_comes_with_the_two_texts_of_the_disk(tmp_path: Path) -> None:
    files = GuardianFiles(tmp_path, LOGIN)
    document = write_lock_text(files)
    found = bridge.read_lock_texts(files)
    assert found is not None
    lock, texts = found
    assert lock == bridge.read_lock(files)
    assert texts == bridge.LockTexts(origin_text=document["origin"], since_text=document["since_utc"])


@pytest.mark.parametrize(
    "since",
    [
        "2026-12-21T12:00:00Z",
        "2026-12-21T12:00:00.100Z",
        "2026-12-21T12:00:00.123456Z",
        "2026-12-21T12:00:00+00:00",  # illisible pour le gardien : ``named_lock`` refuse, pas cette lecture
        "2026-12-21 12:00:00Z",
    ],
)
def test_the_texts_are_those_of_the_disk_never_a_rewritten_form(tmp_path: Path, since: str) -> None:
    files = GuardianFiles(tmp_path, LOGIN)
    write_lock_text(files, since_utc=since, origin="OWNER_CLI")
    found = bridge.read_lock_texts(files)
    assert found is not None
    assert found[1] == bridge.LockTexts(origin_text="OWNER_CLI", since_text=since)


def test_a_space_is_kept_as_written_not_trimmed(tmp_path: Path) -> None:
    files = GuardianFiles(tmp_path, LOGIN)
    write_lock_text(files, origin=" OWNER CLI ")
    found = bridge.read_lock_texts(files)
    assert found is not None
    assert found[1] == bridge.LockTexts(origin_text=" OWNER CLI ", since_text="2026-12-21T12:00:00Z")


def test_the_texts_given_to_the_journal_name_the_lock_and_no_other(tmp_path: Path) -> None:
    """Aller-retour : le couple lu ici est celui que ``named_lock`` reconnaît, et lui seul."""
    files = GuardianFiles(tmp_path, LOGIN)
    write_lock_text(files)
    found = bridge.read_lock_texts(files)
    assert found is not None
    texts = found[1]
    assert texts is not None
    seen = bridge.named_lock(files, [(texts.origin_text, texts.since_text)])
    assert seen is not None
    assert (seen.origin, seen.since_utc) == (texts.origin_text, texts.since_text)
    assert bridge.named_lock(files, [(texts.origin_text, "2026-12-21T12:00:01Z")]) is None


def test_reading_changes_nothing_on_the_disk(tmp_path: Path) -> None:
    files = GuardianFiles(tmp_path, LOGIN)
    write_lock_text(files)
    before = files.lock_path.read_bytes()
    names_before = sorted(path.name for path in tmp_path.iterdir())
    bridge.read_lock_texts(files)
    assert files.lock_path.read_bytes() == before
    assert sorted(path.name for path in tmp_path.iterdir()) == names_before


# --- les refus de read_lock restent les siens --------------------------------------------------------------------


def test_no_lock_file_is_none_and_a_missing_folder_is_doubt(tmp_path: Path) -> None:
    files = GuardianFiles(tmp_path, LOGIN)
    assert bridge.read_lock_texts(files) is None
    gone = tmp_path / "disparu"
    gone.mkdir()
    folder = GuardianFiles(gone, LOGIN)
    gone.rmdir()  # le dossier commun disparaît après la construction : rien ne dit qu'aucun verrou n'est posé
    with pytest.raises(GuardianFileError, match="dossier commun"):
        bridge.read_lock_texts(folder)


@pytest.mark.parametrize(
    ("over", "message"),
    [
        ({"login": LOGIN + 1}, "autre compte"),
        ({"level": "NONE"}, "NONE"),
        ({"protocol": 2}, "contrat"),
        ({"since_utc": "2026-12-21T12:00:00Z\u00a0"}, "contrat"),  # espace insécable : pas un instant
        ({"since_utc": "2026-12-21T12:00:00\x7fZ"}, "contrat"),  # DEL
    ],
)
def test_a_lock_that_read_lock_refuses_is_refused_with_its_message(
    tmp_path: Path, over: dict[str, Any], message: str
) -> None:
    files = GuardianFiles(tmp_path, LOGIN)
    write_lock_text(files, **over)
    with pytest.raises(GuardianFileError, match=message) as refused:
        bridge.read_lock(files)
    with pytest.raises(GuardianFileError) as again:
        bridge.read_lock_texts(files)
    assert str(again.value) == str(refused.value)


# --- sans texte sûr, le verrou est rendu seul ------------------------------------------------------------------


def test_a_text_of_forty_characters_is_kept_and_forty_one_is_not(tmp_path: Path) -> None:
    files = GuardianFiles(tmp_path, LOGIN)
    forty = "2026-12-21T12:00:00." + "1" * 19 + "Z"
    assert len(forty) == bridge.LOCK_TEXT_MAX == 40
    write_lock_text(files, since_utc=forty)
    found = bridge.read_lock_texts(files)
    assert found is not None and found[1] == bridge.LockTexts("GUARDIAN-3-5000000", forty)
    write_lock_text(files, since_utc=forty[:-1] + "1Z")
    found = bridge.read_lock_texts(files)
    assert found is not None
    assert found[0].level is KillSwitchLevel.CLOSE_ALL_AND_LOCK
    assert found[1] is None


def test_the_bound_is_the_one_of_the_heartbeat_contract() -> None:
    LockSeen(origin="o" * bridge.LOCK_TEXT_MAX, since_utc="s" * bridge.LOCK_TEXT_MAX)
    with pytest.raises(ValueError, match="at most"):
        LockSeen(origin="o" * (bridge.LOCK_TEXT_MAX + 1), since_utc="s")
    with pytest.raises(ValueError, match="at most"):
        LockSeen(origin="o", since_utc="s" * (bridge.LOCK_TEXT_MAX + 1))


@pytest.mark.parametrize(
    "over",
    [
        {"origin": "GUARDIAN-é"},  # hors ASCII
        {"origin": "GUARDIAN\t3"},  # caractère de contrôle
        {"origin": "GUARDIAN\n3"},
        {"origin": ""},  # vide : ``LockSeen`` le refuse
    ],
)
def test_a_text_that_is_not_printable_ascii_is_not_kept_and_the_lock_is_still_returned(
    tmp_path: Path, over: dict[str, Any]
) -> None:
    files = GuardianFiles(tmp_path, LOGIN)
    write_lock_text(files, **over)
    found = bridge.read_lock_texts(files)
    assert found is not None
    assert found[0] == bridge.read_lock(files)
    assert found[1] is None


def test_a_file_that_changes_between_the_two_reads_gives_no_texts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le verrou validé et les textes viennent du même contenu : sinon, aucun texte (jamais un autre verrou)."""
    files = GuardianFiles(tmp_path, LOGIN)
    write_lock_text(files)
    original = bridge.read_lock

    def read_then_replaced(given: GuardianFiles) -> Any:
        lock = original(given)
        write_lock_text(given, since_utc="2026-12-21T12:30:00Z", origin="OWNER_CLI")
        return lock

    monkeypatch.setattr(bridge, "read_lock", read_then_replaced)
    found = bridge.read_lock_texts(files)
    assert found is not None
    assert found[0].origin == example("lock_guardian")["origin"]  # le verrou lu avant le remplacement
    assert found[1] is None


def test_a_file_that_disappears_between_the_two_reads_gives_no_texts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = GuardianFiles(tmp_path, LOGIN)
    write_lock_text(files)
    original = bridge.read_lock

    def read_then_removed(given: GuardianFiles) -> Any:
        lock = original(given)
        given.lock_path.rename(tmp_path / "ailleurs.json")
        return lock

    monkeypatch.setattr(bridge, "read_lock", read_then_removed)
    found = bridge.read_lock_texts(files)
    assert found is not None
    assert found[1] is None


def test_the_lock_document_is_untouched_by_the_reading_helpers(tmp_path: Path) -> None:
    files = GuardianFiles(tmp_path, LOGIN)
    document = write_lock_text(files)
    bridge.read_lock_texts(files)
    assert json.loads(files.lock_path.read_bytes()) == document
