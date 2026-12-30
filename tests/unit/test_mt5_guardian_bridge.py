"""Pont de fichiers entre le connecteur et le gardien MQL5 (jalon 1.8.1 ; ADR 0027 ; `docs/contracts/README.md`,
section « Gardien MQL5 »).

Tout se passe dans un dossier temporaire : l'emplacement du dossier commun des terminaux reste une hypothèse nommée,
relevée en démo ; aucun terminal réel n'est touché.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests.factories import mandate
from tests.guardian_support import write_as_guardian
from traderia.core.contracts import (
    GuardianConfig,
    GuardianRules,
    GuardianStatus,
    Heartbeat,
    LockFile,
    RearmDocument,
)
from traderia.core.contracts.enums import KillSwitchLevel
from traderia.core.ids import uuid7
from traderia.core.ports import FixedClock
from traderia.core.signing import seal
from traderia.mt5 import guardian_bridge as bridge
from traderia.mt5.guardian_bridge import (
    COMMON_FILES_HYPOTHESIS,
    STATUS_MAX_AGE_HYPOTHESIS,
    GuardianFileError,
    GuardianFiles,
    HeartbeatWriter,
    assess_guardian,
    guardian_config,
    read_lock,
    read_status,
    release_lock,
    write_config,
    write_lock,
)

pytestmark = pytest.mark.unit

LOGIN = 51234567
NOW = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
ENVELOPE = "ab" * 32
MAGIC = 770001  # celui du connecteur, que le gardien publie (ADR 0051)
L = KillSwitchLevel


@pytest.fixture
def files(tmp_path: Path) -> GuardianFiles:
    return GuardianFiles(tmp_path, LOGIN)


def config() -> GuardianConfig:
    return guardian_config(mandate(), login=LOGIN, envelope_sha256=ENVELOPE, managed_magics=(7001,), now=NOW)


def status(**over: Any) -> GuardianStatus:
    base: dict[str, Any] = {
        "login": LOGIN,
        "written_at_server": "2026.12.09 12:00:00",
        "ea_version": "1.0.0",
        "can_close": True,
        "trade_flags": {
            "terminal_connected": True,
            "terminal_trade_allowed": True,
            "mql_trade_allowed": True,
            "account_trade_allowed": True,
            "account_trade_expert": True,
        },
        "guardian_magic": MAGIC,
        "balance": Decimal(100),
        "equity": Decimal(100),
        "lock_state": L.NONE,
        "heartbeat_age_seconds": 2,
        "positions_open": 0,
        "positions_without_stop": 0,
        "config_sha256": None,
    }
    base.update(over)
    return GuardianStatus.model_validate(base)


def put_status(files: GuardianFiles, value: GuardianStatus | str, *, age_seconds: float = 1) -> None:
    text = value if isinstance(value, str) else value.model_dump_json()
    files.status_path.write_text(text, encoding="utf-8")
    stamp = (NOW - timedelta(seconds=age_seconds)).timestamp()
    os.utime(files.status_path, (stamp, stamp))


# --- fichiers et écriture atomique ---------------------------------------------------------------------------------


def test_file_names_follow_the_protocol(files: GuardianFiles, tmp_path: Path) -> None:
    assert files.heartbeat_path == tmp_path / f"traderia_{LOGIN}_heartbeat.json"
    assert files.lock_path == tmp_path / f"traderia_{LOGIN}_lock.json"
    assert files.status_path == tmp_path / f"traderia_{LOGIN}_guardian.json"
    assert files.config_path == tmp_path / f"traderia_{LOGIN}_config.json"


def test_the_common_folder_is_injected_and_named_as_a_hypothesis(tmp_path: Path) -> None:
    assert COMMON_FILES_HYPOTHESIS == "H-GUARD-01"
    assert STATUS_MAX_AGE_HYPOTHESIS == "H-GUARD-02"
    with pytest.raises(GuardianFileError, match="dossier"):
        GuardianFiles(tmp_path / "absent", LOGIN)


def test_a_config_is_written_atomically_in_compact_utf8_and_its_hash_is_the_file_s(files: GuardianFiles) -> None:
    cfg = config()
    digest = write_config(files, cfg)
    raw = files.config_path.read_bytes()
    assert digest == hashlib.sha256(raw).hexdigest()
    assert b"\n" not in raw and b": " not in raw  # JSON compact
    assert GuardianConfig.model_validate_json(raw) == cfg
    assert [p.name for p in files.directory.iterdir()] == [files.config_path.name]  # aucun fichier temporaire


def test_a_failed_replace_leaves_the_previous_file_and_no_temporary(
    files: GuardianFiles, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_config(files, config())
    before = files.config_path.read_bytes()

    def broken(*_: object) -> None:
        raise PermissionError("cible tenue")

    monkeypatch.setattr(bridge, "_replace", broken)
    newer = guardian_config(
        mandate(version=2, supersedes_version=1), login=LOGIN, envelope_sha256=ENVELOPE, managed_magics=(7001,), now=NOW
    )
    with pytest.raises(GuardianFileError):
        write_config(files, newer)
    assert files.config_path.read_bytes() == before
    assert [p.name for p in files.directory.iterdir()] == [files.config_path.name]


def test_the_config_carries_the_signed_mandate_rules(files: GuardianFiles) -> None:
    rules = GuardianRules(on_heartbeat_stale="CLOSE_ALL", margin_level_emergency_pct=Decimal(80))
    cfg = guardian_config(
        mandate(guardian=rules), login=LOGIN, envelope_sha256=ENVELOPE, managed_magics=(7001, 7002), now=NOW
    )
    assert (cfg.mandate_id, cfg.mandate_version, cfg.mandate_envelope_sha256) == ("m1-demo", 1, ENVELOPE)
    assert cfg.rules == rules
    assert cfg.managed_magics == (7001, 7002)
    assert cfg.written_at_utc == NOW


# --- battement de cœur ------------------------------------------------------------------------------------------


def test_the_heartbeat_counts_up_and_reports_the_kill_level(files: GuardianFiles) -> None:
    clock = FixedClock(NOW)
    writer = HeartbeatWriter(files, clock)
    first = writer.beat("CONNECTED", L.NONE)
    clock.advance(5)
    second = writer.beat("PAUSED", L.PAUSE_ENTRIES)
    assert (first.seq, second.seq) == (0, 1)
    on_disk = Heartbeat.model_validate_json(files.heartbeat_path.read_bytes())
    assert on_disk == second
    assert (on_disk.login, on_disk.written_at_utc, on_disk.kill_level) == (
        LOGIN,
        NOW + timedelta(seconds=5),
        L.PAUSE_ENTRIES,
    )


# --- verrou : il ne fait que monter --------------------------------------------------------------------------------


def lock(level: KillSwitchLevel, origin: str = "OWNER_CLI") -> LockFile:
    return LockFile(login=LOGIN, level=level, since_utc=NOW, origin=origin, reason="essai")


def test_a_lock_is_written_and_read_back(files: GuardianFiles) -> None:
    assert read_lock(files) is None
    write_lock(files, lock(L.PAUSE_ENTRIES))
    assert read_lock(files) == lock(L.PAUSE_ENTRIES)
    write_lock(files, lock(L.CLOSE_ALL_AND_LOCK))
    current = read_lock(files)
    assert current is not None
    assert current.level is L.CLOSE_ALL_AND_LOCK


def test_a_lock_never_goes_down_and_never_says_none(files: GuardianFiles) -> None:
    with pytest.raises(GuardianFileError, match="réarmement"):
        write_lock(files, lock(L.NONE))
    write_lock(files, lock(L.CLOSE_ALL_AND_LOCK))
    with pytest.raises(GuardianFileError, match="baisser"):
        write_lock(files, lock(L.PAUSE_ENTRIES))
    current = read_lock(files)
    assert current is not None
    assert current.level is L.CLOSE_ALL_AND_LOCK
    assert not any(hasattr(bridge, name) for name in ("remove_lock", "clear_lock", "delete_lock"))


def test_a_lock_of_another_account_is_refused(files: GuardianFiles) -> None:
    with pytest.raises(GuardianFileError, match="compte"):
        write_lock(files, LockFile(login=LOGIN + 1, level=L.PAUSE_ENTRIES, since_utc=NOW, origin="x", reason=""))


def test_only_the_strongest_level_goes_over_an_unreadable_lock(files: GuardianFiles) -> None:
    files.lock_path.write_bytes(b"{")
    with pytest.raises(GuardianFileError, match="illisible"):
        write_lock(files, lock(L.PAUSE_ENTRIES))  # elle pourrait abaisser un verrou plus fort
    write_lock(files, lock(L.CLOSE_ALL_AND_LOCK))
    assert read_lock(files) == lock(L.CLOSE_ALL_AND_LOCK)


OWNER = Ed25519PrivateKey.generate()
ACCOUNT = "xm-demo-a"


def release(files: GuardianFiles, expected: LockFile, *, remaining: LockFile | None = None, **over: Any) -> None:
    document = RearmDocument(
        document_id=uuid7(),
        issued_at=NOW,
        valid_until=NOW + timedelta(hours=1),
        account_refs=over.get("account_refs", (ACCOUNT,)),
        lock_command_id=uuid7(),
        lock_level=over.get("lock_level", expected.level),
        reason="vérifié",
    )
    release_lock(
        files,
        account_ref=ACCOUNT,
        expected=expected,
        remaining=remaining,
        authorization=seal(document, over.get("key", OWNER), "owner-2026", NOW),
        public_keys={"owner-2026": OWNER.public_key()},
    )


def test_a_signed_document_releases_the_lock_it_aims_at(files: GuardianFiles) -> None:
    write_lock(files, lock(L.CLOSE_ALL_AND_LOCK))
    release(files, lock(L.CLOSE_ALL_AND_LOCK), remaining=lock(L.PAUSE_ENTRIES))
    assert read_lock(files) == lock(L.PAUSE_ENTRIES)
    release(files, lock(L.PAUSE_ENTRIES))
    assert list(files.directory.iterdir()) == []


@pytest.mark.parametrize(
    "over",
    [
        {"key": Ed25519PrivateKey.generate()},
        {"account_refs": ("xm-demo-b",)},
        {"lock_level": L.PAUSE_ENTRIES},
    ],
)
def test_a_lock_is_not_released_without_a_matching_signature(files: GuardianFiles, over: dict[str, Any]) -> None:
    write_lock(files, lock(L.CLOSE_ALL_AND_LOCK))
    with pytest.raises(GuardianFileError):
        release(files, lock(L.CLOSE_ALL_AND_LOCK), **over)
    assert read_lock(files) == lock(L.CLOSE_ALL_AND_LOCK)


def guardian_writes_before(monkeypatch: pytest.MonkeyPatch, files: GuardianFiles, value: LockFile) -> None:
    """Le gardien pose ``value`` juste avant le prochain déplacement de fichier du pont."""
    originals = {name: getattr(bridge, name) for name in ("_move_new", "_rename")}

    def before(name: str) -> Any:
        def guardian_first(source: Path, target: Path) -> Any:
            for other, original in originals.items():
                monkeypatch.setattr(bridge, other, original)
            write_as_guardian(files, value)
            return originals[name](source, target)

        return guardian_first

    for name in originals:
        monkeypatch.setattr(bridge, name, before(name))


def test_a_lock_replaced_meanwhile_is_put_back(files: GuardianFiles, monkeypatch: pytest.MonkeyPatch) -> None:
    write_lock(files, lock(L.CLOSE_ALL_AND_LOCK))
    guardian = lock(L.CLOSE_ALL_AND_LOCK, origin="GUARDIAN")
    guardian_writes_before(monkeypatch, files, guardian)
    with pytest.raises(GuardianFileError, match="remplacé"):
        release(files, lock(L.CLOSE_ALL_AND_LOCK))
    assert read_lock(files) == guardian
    assert [p.name for p in files.directory.iterdir()] == [files.lock_path.name]


@pytest.mark.parametrize("already_paused", [False, True])
def test_a_guardian_lock_written_during_a_pause_is_not_lowered(
    files: GuardianFiles, monkeypatch: pytest.MonkeyPatch, already_paused: bool
) -> None:
    if already_paused:
        write_lock(files, lock(L.PAUSE_ENTRIES))
    guardian = lock(L.CLOSE_ALL_AND_LOCK, origin="GUARDIAN")
    guardian_writes_before(monkeypatch, files, guardian)
    with pytest.raises(GuardianFileError, match="baisser"):
        write_lock(files, lock(L.PAUSE_ENTRIES, origin="TELEGRAM"))
    assert read_lock(files) == guardian


def test_a_covered_lock_stays_on_disk_until_it_is_forgotten(files: GuardianFiles) -> None:
    write_as_guardian(files, lock(L.PAUSE_ENTRIES, origin="GUARDIAN"))
    write_lock(files, lock(L.CLOSE_ALL_AND_LOCK))
    ((token, covered),) = bridge.read_set_aside(files)
    assert covered == lock(L.PAUSE_ENTRIES, origin="GUARDIAN")
    assert str(LOGIN) not in token
    bridge.forget_set_aside(files, token)
    assert bridge.read_set_aside(files) == ()
    assert read_lock(files) == lock(L.CLOSE_ALL_AND_LOCK)


def test_an_unreadable_covered_lock_counts_as_the_strongest(files: GuardianFiles) -> None:
    files.lock_path.write_bytes(b"{")
    write_lock(files, lock(L.CLOSE_ALL_AND_LOCK))
    first = bridge.read_set_aside(files)
    assert [found.level for _, found in first] == [L.CLOSE_ALL_AND_LOCK]
    assert bridge.read_set_aside(files) == first  # même identité à chaque lecture


def test_a_lock_left_aside_by_an_interrupted_release_is_not_lost(
    files: GuardianFiles, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_lock(files, lock(L.CLOSE_ALL_AND_LOCK))

    def crash(*_: object) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(bridge, "_aside_lock", crash)  # arrêt du service juste après la mise à l'écart
        with pytest.raises(KeyboardInterrupt):
            release(files, lock(L.CLOSE_ALL_AND_LOCK))
    assert read_lock(files) is None
    assert [found for _, found in bridge.read_set_aside(files)] == [lock(L.CLOSE_ALL_AND_LOCK)]


def test_a_lock_that_cannot_be_rewritten_is_put_back(files: GuardianFiles, monkeypatch: pytest.MonkeyPatch) -> None:
    write_lock(files, lock(L.PAUSE_ENTRIES))
    original = bridge._move_new

    def full_disk(source: Path, target: Path) -> bool:
        if source.suffix == ".tmp":
            raise OSError("disque plein")
        return original(source, target)

    monkeypatch.setattr(bridge, "_move_new", full_disk)
    with pytest.raises(GuardianFileError, match="impossible"):
        write_lock(files, lock(L.CLOSE_ALL_AND_LOCK))
    assert read_lock(files) == lock(L.PAUSE_ENTRIES)


def test_setting_a_lock_aside_never_deletes_the_one_that_follows(
    files: GuardianFiles, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hors Windows : entre le lien et la suppression de l'ancien nom, le gardien a pu écrire un autre verrou."""
    monkeypatch.setattr(bridge, "_RENAME_REFUSES_EXISTING", False)
    write_lock(files, lock(L.PAUSE_ENTRIES))
    guardian = lock(L.CLOSE_ALL_AND_LOCK, origin="GUARDIAN")
    original = os.unlink

    def guardian_first(path: Any, *args: Any, **kwargs: Any) -> None:
        if Path(path) == files.lock_path:
            write_as_guardian(files, guardian)
        original(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", guardian_first)
    write_lock(files, lock(L.CLOSE_ALL_AND_LOCK))
    known = [read_lock(files), *(found for _, found in bridge.read_set_aside(files))]
    assert lock(L.PAUSE_ENTRIES) in known
    assert files.lock_path.exists()
    assert all(found is not None for found in known)


def test_a_lock_created_by_link_is_created_even_if_its_old_name_stays(
    files: GuardianFiles, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hors Windows : le lien a réussi, la suppression du fichier temporaire échoue ; le verrou est bien posé."""
    monkeypatch.setattr(bridge, "_RENAME_REFUSES_EXISTING", False)

    def refused(*_: object, **__: object) -> None:
        raise PermissionError("suppression refusée")

    source = files.directory / "source.tmp"
    source.write_bytes(b"x")
    with monkeypatch.context() as patch:
        patch.setattr(os, "unlink", refused)
        assert bridge._move_new(source, files.lock_path)
    assert files.lock_path.read_bytes() == b"x"


def test_a_missing_folder_is_not_an_absent_lock(files: GuardianFiles) -> None:
    files.directory.rmdir()
    with pytest.raises(GuardianFileError, match="dossier"):
        read_lock(files)
    with pytest.raises(GuardianFileError, match="dossier"):
        bridge.read_set_aside(files)


def test_a_lock_saying_none_is_unreadable(files: GuardianFiles) -> None:
    write_as_guardian(files, lock(L.NONE))
    with pytest.raises(GuardianFileError, match="illisible"):
        read_lock(files)
    write_lock(files, lock(L.CLOSE_ALL_AND_LOCK))
    assert [found.level for _, found in bridge.read_set_aside(files)] == [L.CLOSE_ALL_AND_LOCK]


def test_no_message_carries_the_login(files: GuardianFiles, monkeypatch: pytest.MonkeyPatch) -> None:
    files.lock_path.write_bytes(b"{")
    with pytest.raises(GuardianFileError) as read_error:
        read_lock(files)

    def broken(*_: object) -> None:
        raise PermissionError("cible tenue")

    monkeypatch.setattr(bridge, "_replace", broken)
    with pytest.raises(GuardianFileError) as write_error:
        write_config(files, config())
    assert str(LOGIN) not in f"{read_error.value} {write_error.value}"


# --- état du gardien et évaluation ---------------------------------------------------------------------------------


def test_reading_the_status(files: GuardianFiles) -> None:
    assert read_status(files) is None
    put_status(files, status())
    assert read_status(files) == status()
    put_status(files, "{pas du json")
    with pytest.raises(GuardianFileError, match="illisible"):
        read_status(files)
    put_status(files, status(login=LOGIN + 1))
    with pytest.raises(GuardianFileError, match="compte"):
        read_status(files)


def assess(files: GuardianFiles, expected: str | None = None) -> Any:
    return assess_guardian(
        files,
        expected_config_sha256=expected or ENVELOPE,
        now=NOW,
        expected_magic=MAGIC,
        managed_magics=frozenset({7001}),
        rules=GuardianRules(qualified_ea_version="1.0.0"),
    )


def test_a_fresh_guardian_applying_the_mandate_s_config_allows_new_risk(files: GuardianFiles) -> None:
    digest = write_config(files, config())
    put_status(files, status(config_sha256=digest))
    result = assess(files, digest)
    assert result.allows_new_risk
    assert result.problems == ()


@pytest.mark.parametrize(
    ("setup", "problem"),
    [
        (lambda f, d: None, "absent"),
        (lambda f, d: put_status(f, "{"), "illisible"),
        (lambda f, d: put_status(f, status(config_sha256=d), age_seconds=11), "silencieux"),
        (lambda f, d: put_status(f, status(config_sha256=None)), "aucune configuration"),
        (lambda f, d: put_status(f, status(config_sha256="cd" * 32)), "différente"),
        (lambda f, d: put_status(f, status(config_sha256=d, lock_state=L.PAUSE_ENTRIES)), "verrou"),
        (lambda f, d: put_status(f, status(login=LOGIN + 1, config_sha256=d)), "compte"),
    ],
)
def test_any_doubt_blocks_new_risk(files: GuardianFiles, setup: Any, problem: str) -> None:
    digest = write_config(files, config())
    setup(files, digest)
    result = assess(files, digest)
    assert not result.allows_new_risk
    assert any(problem in p for p in result.problems), result.problems


def test_a_status_from_the_future_is_not_trusted(files: GuardianFiles) -> None:
    digest = write_config(files, config())
    put_status(files, status(config_sha256=digest), age_seconds=-120)
    assert not assess(files, digest).allows_new_risk


def test_the_bridge_never_carries_an_identifier_in_its_problems(files: GuardianFiles) -> None:
    digest = write_config(files, config())
    put_status(files, status(login=LOGIN + 1, config_sha256=digest))
    text = json.dumps(assess(files, digest).problems, ensure_ascii=False)
    assert str(LOGIN) not in text
    assert str(LOGIN + 1) not in text
