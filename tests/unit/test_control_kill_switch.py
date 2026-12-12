"""Arrêt d'urgence à deux niveaux (jalon 1.8.2 ; AC1-19 ; ADR 0008, 0023 et 0027).

Journal local et verrous dans des dossiers temporaires : ni PostgreSQL, ni agent, ni terminal.
"""

from __future__ import annotations

import inspect
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from hypothesis import given, settings
from hypothesis import strategies as st

from tests.guardian_support import write_as_guardian
from traderia.config import DocumentRefusedError
from traderia.control.kill_switch import JournalNotInitialisedError, KillSwitch, RearmRefusedError, initialise_journal
from traderia.control.risk.rules import check_kill_switch
from traderia.core.contracts import KillSwitchCommand, LockFile, RearmDocument, SignedEnvelope
from traderia.core.contracts.enums import KillSwitchLevel, KillSwitchOrigin
from traderia.core.ids import uuid7
from traderia.core.ports import ClockRegressionError, FixedClock
from traderia.core.signing import SignatureError, seal
from traderia.mt5 import guardian_bridge as bridge_module
from traderia.mt5.guardian_bridge import GuardianFiles, read_lock
from traderia.mt5.guardian_locks import GuardianLocks
from traderia.storage.chained_log import ChainIntegrityError, file_lock

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)
A, B = "xm-demo-a", "xm-demo-b"
LOGINS = {A: 51234567, B: 51234568}
OWNER = Ed25519PrivateKey.generate()
KEYS = {"owner-2026": OWNER.public_key()}
L = KillSwitchLevel
PAUSE, CLOSE = L.PAUSE_ENTRIES, L.CLOSE_ALL_AND_LOCK


class Bench:
    """Un poste : dossier commun, journal local, horloge. ``restart`` rejoue un redémarrage du service."""

    def __init__(self, root: Path) -> None:
        self.common = root / "common"
        self.common.mkdir()
        self.journal = root / "state" / "kill_switch.jsonl"
        self.clock = FixedClock(NOW)
        self.files = {ref: GuardianFiles(self.common, login) for ref, login in LOGINS.items()}
        initialise_journal(self.journal, self.clock)
        self.switch = self.restart()

    def restart(self) -> KillSwitch:
        self.switch = KillSwitch(self.journal, GuardianLocks(self.files, KEYS), self.clock)
        return self.switch

    def stop(self, level: KillSwitchLevel = CLOSE, *accounts: str, **over: Any) -> KillSwitchCommand:
        base: dict[str, Any] = {
            "command_id": uuid7(),
            "issued_at": self.clock.now(),
            "level": level,
            "origin": KillSwitchOrigin.OWNER_CLI,
            "reason": "essai",
            "account_refs": accounts,
        }
        command = KillSwitchCommand.model_validate(base | over)
        self.switch.engage(command)
        return command

    def document(self, command: KillSwitchCommand, *accounts: str, **over: Any) -> RearmDocument:
        base: dict[str, Any] = {
            "document_id": uuid7(),
            "issued_at": self.clock.now(),
            "valid_until": self.clock.now() + timedelta(hours=1),
            "account_refs": accounts or (A, B),
            "lock_command_id": command.command_id,
            "lock_level": command.level,
            "reason": "vérifié",
        }
        return RearmDocument.model_validate(base | over)

    def sealed(self, document: RearmDocument, signer: Ed25519PrivateKey = OWNER) -> SignedEnvelope:
        return seal(document, signer, "owner-2026", self.clock.now())

    def rearm(self, command: KillSwitchCommand, *accounts: str, **over: Any) -> tuple[str, ...]:
        self.clock.advance(1)
        return self.switch.rearm(self.sealed(self.document(command, *accounts, **over)), KEYS)

    def level(self, account: str = A) -> KillSwitchLevel | None:
        state = self.switch.state(account)
        return None if state is None else state.level

    def lock_level(self, account: str = A) -> KillSwitchLevel | None:
        lock = read_lock(self.files[account])
        return None if lock is None else lock.level

    def guardian_lock(self, account: str = A, level: KillSwitchLevel = CLOSE) -> LockFile:
        lock = LockFile(
            login=LOGINS[account], level=level, since_utc=self.clock.now(), origin="GUARDIAN", reason="marge"
        )
        write_as_guardian(self.files[account], lock)
        return lock


@pytest.fixture
def bench(tmp_path: Path) -> Bench:
    return Bench(tmp_path)


# --- deux niveaux, effet immédiat ----------------------------------------------------------------------------------


def test_without_any_stop_the_state_is_none_and_entries_pass(bench: Bench) -> None:
    state = bench.switch.state(A)
    assert state is not None
    assert state.level is L.NONE
    assert check_kill_switch(state=state).passed


@pytest.mark.parametrize("level", [PAUSE, CLOSE])
def test_a_stop_blocks_entries_and_writes_the_lock_of_every_account(bench: Bench, level: KillSwitchLevel) -> None:
    command = bench.stop(level)
    for account in (A, B):
        state = bench.switch.state(account)
        assert state is not None
        assert (state.level, state.origin, state.reason) == (level, command.origin, "essai")
        assert state.rearm_requires_owner
        assert not check_kill_switch(state=state).passed
        assert bench.lock_level(account) is level


def test_a_targeted_stop_leaves_the_other_account_alone(bench: Bench) -> None:
    bench.stop(CLOSE, B)
    assert (bench.level(A), bench.level(B)) == (L.NONE, CLOSE)
    assert (bench.lock_level(A), bench.lock_level(B)) == (None, CLOSE)


def test_a_stop_escalates_and_never_goes_down(bench: Bench) -> None:
    bench.stop(PAUSE)
    bench.stop(CLOSE)
    bench.stop(PAUSE)
    assert bench.level() is CLOSE
    assert bench.lock_level() is CLOSE


def test_the_lock_is_on_disk_before_the_journal_is_touched(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[KillSwitchLevel | None] = []
    original = bench.switch._journal.append

    def spy(build: Any) -> Any:
        seen.append(bench.lock_level())
        return original(build)

    monkeypatch.setattr(bench.switch._journal, "append", spy)
    bench.stop(CLOSE)
    assert seen[0] is CLOSE


def test_a_stop_for_an_unknown_account_is_reported(bench: Bench) -> None:
    command = KillSwitchCommand(
        command_id=uuid7(),
        issued_at=NOW,
        level=CLOSE,
        origin=KillSwitchOrigin.TELEGRAM,
        reason="",
        account_refs=("xx-c",),
    )
    assert any("xx-c" in failure for failure in bench.switch.engage(command))
    assert bench.level("xx-c") is CLOSE
    assert bench.switch.state("xx-d") is None  # compte sans verrou connu : indisponible, donc entrées refusées


# --- pannes : l'arrêt tient toujours ---------------------------------------------------------------------------------


def corrupt(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"{pas du json\n")


def test_a_broken_journal_never_prevents_a_stop(bench: Bench) -> None:
    corrupt(bench.journal)
    switch = bench.restart()
    assert switch.state(A) is None  # état inconnu : entrées refusées
    command = KillSwitchCommand(
        command_id=uuid7(), issued_at=NOW, level=CLOSE, origin=KillSwitchOrigin.OWNER_CLI, reason="essai"
    )
    failures = switch.engage(command)
    assert failures
    assert bench.lock_level() is CLOSE
    assert bench.level() is CLOSE


def test_a_stop_kept_in_memory_reaches_the_journal_when_it_is_back(bench: Bench) -> None:
    corrupt(bench.journal)
    command = bench.stop(CLOSE)
    bench.journal.unlink()
    bench.journal.with_name(bench.journal.name + ".head").unlink(missing_ok=True)
    initialise_journal(bench.journal, bench.clock)
    assert bench.switch.sync() == ()
    bench.restart()
    assert [c.command_id for c in bench.switch.active_stops(A)] == [command.command_id]


def test_an_unwritable_lock_still_blocks_entries_and_is_reported(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: object) -> None:
        raise PermissionError("cible tenue")

    with monkeypatch.context() as patch:
        patch.setattr("traderia.mt5.guardian_bridge._move_new", broken)
        command = KillSwitchCommand(
            command_id=uuid7(), issued_at=NOW, level=CLOSE, origin=KillSwitchOrigin.OWNER_CLI, reason="essai"
        )
        failures = bench.switch.engage(command)
        assert failures
        assert bench.level() is CLOSE
    assert bench.switch.sync() == ()  # la pose est reprise dès que possible
    assert bench.lock_level() is CLOSE


def test_close_all_goes_through_an_unreadable_lock(bench: Bench) -> None:
    bench.files[A].lock_path.write_bytes(b"{")
    assert bench.switch.state(A) is None
    bench.stop(CLOSE)
    assert bench.lock_level() is CLOSE


def test_failures_never_carry_a_login(bench: Bench) -> None:
    bench.files[A].lock_path.write_bytes(b"{")
    text = " ".join(bench.switch.sync())
    assert text
    assert not any(str(login) in text for login in LOGINS.values())


# --- redémarrage, verrou effacé, verrou du gardien -----------------------------------------------------------------


def test_a_restart_keeps_the_stop(bench: Bench) -> None:
    bench.stop(PAUSE)
    bench.restart()
    assert bench.level() is PAUSE


def test_a_deleted_lock_file_is_put_back(bench: Bench) -> None:
    bench.stop(CLOSE)
    bench.files[A].lock_path.unlink()
    bench.restart()
    assert bench.level() is CLOSE  # le journal suffit à bloquer les entrées
    assert bench.switch.sync() == ()
    assert bench.lock_level() is CLOSE


def test_a_lost_journal_does_not_lift_the_lock(bench: Bench) -> None:
    bench.stop(CLOSE)
    for path in bench.journal.parent.iterdir():
        path.unlink()
    bench.restart()
    assert bench.level() is CLOSE
    bench.switch.sync()
    assert bench.lock_level() is CLOSE


def lose_everything(bench: Bench) -> None:
    for path in [*bench.journal.parent.iterdir(), *bench.common.iterdir()]:
        path.unlink()


def test_lost_files_are_not_a_first_start(bench: Bench) -> None:
    bench.stop(CLOSE)
    lose_everything(bench)
    bench.restart()
    assert bench.switch.state(A) is None
    assert not check_kill_switch(state=bench.switch.state(A)).passed
    assert bench.switch.sync() != ()
    assert bench.switch.state(A) is None  # rien ne recrée le journal tout seul


def test_an_empty_journal_is_unavailable(bench: Bench) -> None:
    lose_everything(bench)
    bench.journal.write_bytes(b"")
    bench.restart()
    assert bench.switch.state(A) is None


def test_a_stop_never_initialises_the_journal(bench: Bench) -> None:
    lose_everything(bench)
    bench.restart()
    bench.stop(CLOSE)
    assert (bench.level(), bench.lock_level()) == (CLOSE, CLOSE)
    with pytest.raises(JournalNotInitialisedError):
        bench.switch.active_stops(A)
    initialise_journal(bench.journal, bench.clock)
    assert bench.switch.sync() == ()
    assert len(bench.switch.active_stops(A)) == 1


def test_the_initialisation_happens_once_and_never_hides_a_lock(bench: Bench) -> None:
    with pytest.raises(ChainIntegrityError, match="déjà"):
        initialise_journal(bench.journal, bench.clock)
    bench.stop(CLOSE)
    for path in bench.journal.parent.iterdir():
        path.unlink()
    initialise_journal(bench.journal, bench.clock)
    bench.restart()
    assert bench.level() is CLOSE
    assert bench.switch.sync() == ()
    assert len(bench.switch.active_stops(A)) == 1


def test_a_held_file_never_prevents_the_construction(bench: Bench) -> None:
    held = bridge_module._new_aside(bench.files[A])
    held.mkdir()  # illisible comme un fichier tenu par un antivirus
    bench.restart()
    assert bench.switch.state(A) is None
    assert bench.level(B) is L.NONE
    assert any(A in failure for failure in bench.switch.sync())
    bench.stop(CLOSE)
    assert (bench.level(A), bench.lock_level(A), bench.lock_level(B)) == (CLOSE, CLOSE, CLOSE)
    held.rmdir()
    assert bench.switch.sync() == ()


def test_a_busy_journal_holds_up_neither_the_state_nor_a_stop(bench: Bench) -> None:
    with file_lock(bench.journal.with_name(bench.journal.name + ".lock")):
        start = time.monotonic()
        assert bench.switch.state(A) is None
        assert time.monotonic() - start < 2
        start = time.monotonic()
        bench.stop(CLOSE)
        assert time.monotonic() - start < 10
        assert (bench.level(), bench.lock_level()) == (CLOSE, CLOSE)
    assert bench.switch.sync() == ()


# --- le gardien écrit à tout instant --------------------------------------------------------------------------------


def _escalate(bench: Bench) -> None:
    bench.stop(PAUSE, A)
    bench.stop(CLOSE, A)


def _first_lock(bench: Bench) -> None:
    bench.stop(PAUSE, A)


def _equal_replacement(bench: Bench) -> None:
    first = bench.stop(CLOSE, A)
    bench.stop(CLOSE, A)
    bench.rearm(first, A)


def _remaining(bench: Bench) -> None:
    first = bench.stop(CLOSE, A)
    bench.stop(PAUSE, A)
    bench.rearm(first, A)


def _full_release(bench: Bench) -> None:
    bench.rearm(bench.stop(CLOSE, A), A)


@pytest.mark.parametrize("moments", [(1,), (2,), (3,), (4,), (5,), (1, 2), (2, 3), (3, 4), (4, 5), (1, 2, 3)])
@pytest.mark.parametrize("scenario", [_first_lock, _escalate, _equal_replacement, _remaining, _full_release])
@pytest.mark.parametrize("rename_refuses_existing", [True, False])  # Windows ; autres systèmes (lien physique)
def test_a_guardian_lock_written_at_any_moment_is_neither_lowered_nor_forgotten(
    bench: Bench,
    monkeypatch: pytest.MonkeyPatch,
    scenario: Any,
    moments: tuple[int, ...],
    rename_refuses_existing: bool,
) -> None:
    if rename_refuses_existing and sys.platform != "win32":
        pytest.skip("os.rename écrase hors Windows")
    monkeypatch.setattr(bridge_module, "_RENAME_REFUSES_EXISTING", rename_refuses_existing)
    calls = 0
    last: LockFile | None = None

    def interleave(original: Any) -> Any:
        def interleaved(source: Path, target: Path) -> Any:
            nonlocal calls, last
            calls += 1
            if calls in moments:
                bench.clock.advance(1)
                last = bench.guardian_lock(A)
            return original(source, target)

        return interleaved

    for name in ("_move_new", "_rename"):
        monkeypatch.setattr(bridge_module, name, interleave(getattr(bridge_module, name)))
    scenario(bench)
    if 1 in moments:
        assert last is not None
    if last is None:
        return
    assert bench.level(A) is CLOSE
    assert bench.lock_level(A) is CLOSE
    for _ in range(3):
        if bench.switch.sync() == ():
            break
    assert bench.switch.sync() == ()
    assert (bench.level(A), bench.lock_level(A)) == (CLOSE, CLOSE)
    assert KillSwitchOrigin.GUARDIAN in {c.origin for c in bench.switch.active_stops(A)}


def test_a_crash_before_the_journal_does_not_forget_a_covered_guardian_lock(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench.guardian_lock(A, PAUSE)

    def crash() -> tuple[str, ...]:
        raise KeyboardInterrupt

    monkeypatch.setattr(bench.switch, "sync", crash)
    with pytest.raises(KeyboardInterrupt):
        bench.stop(CLOSE)
    bench.restart()
    assert bench.switch.sync() == ()
    (strong,) = [c for c in bench.switch.active_stops(A) if c.level is CLOSE]
    bench.rearm(strong, A)
    assert (bench.level(A), bench.lock_level(A)) == (PAUSE, PAUSE)


def test_a_guardian_lock_becomes_a_stop_the_owner_can_aim_at(bench: Bench) -> None:
    bench.guardian_lock(A)
    assert bench.level(A) is CLOSE  # bloqué avant même la synchronisation
    assert bench.switch.sync() == ()
    assert bench.switch.sync() == ()  # une seule reprise
    (stop,) = bench.switch.active_stops(A)
    assert (stop.origin, stop.level, stop.account_refs) == (KillSwitchOrigin.GUARDIAN, CLOSE, (A,))
    assert bench.level(B) is L.NONE
    assert bench.rearm(stop, A) == ()
    assert bench.level(A) is L.NONE
    assert bench.lock_level(A) is None


def test_a_guardian_lock_covered_by_a_stronger_stop_is_not_forgotten(bench: Bench) -> None:
    bench.guardian_lock(A, PAUSE)
    command = bench.stop(CLOSE)
    assert len(bench.switch.active_stops(A)) == 2
    bench.rearm(command)
    assert (bench.level(A), bench.lock_level(A)) == (PAUSE, PAUSE)


def test_the_same_command_twice_counts_once_even_after_a_rearm_and_a_restart(bench: Bench) -> None:
    command = bench.stop(CLOSE)
    bench.switch.engage(command)
    assert len(bench.switch.active_stops(A)) == 1
    bench.rearm(command)
    bench.restart()
    bench.switch.engage(command)  # message rejoué : l'arrêt levé ne renaît pas
    assert bench.level() is L.NONE
    assert bench.lock_level() is None


# --- réarmement : document signé, à usage unique, qui vise un arrêt précis -----------------------------------------


@pytest.mark.parametrize("level", [PAUSE, CLOSE])
def test_a_signed_document_rearms(bench: Bench, level: KillSwitchLevel) -> None:
    command = bench.stop(level)
    assert bench.rearm(command) == ()
    for account in (A, B):
        assert bench.level(account) is L.NONE
        assert bench.lock_level(account) is None
    bench.restart()
    assert bench.level() is L.NONE


def test_a_document_is_used_once(bench: Bench) -> None:
    command = bench.stop(CLOSE)
    document = bench.document(command, A)
    envelope = bench.sealed(document)
    bench.switch.rearm(envelope, KEYS)
    bench.restart()
    with pytest.raises(RearmRefusedError, match="déjà"):
        bench.switch.rearm(envelope, KEYS)
    bench.clock.advance(1)
    with pytest.raises(RearmRefusedError, match="déjà"):  # même document, nouvelle enveloppe
        bench.switch.rearm(bench.sealed(document), KEYS)
    assert bench.level(B) is CLOSE


def test_a_document_never_lifts_another_stop(bench: Bench) -> None:
    first = bench.stop(CLOSE)
    bench.clock.advance(5)
    later = bench.stop(PAUSE)
    bench.rearm(first)
    assert bench.level() is PAUSE
    assert bench.lock_level() is PAUSE  # le verrou redescend au niveau de l'arrêt restant, pas plus bas
    bench.rearm(later)
    assert bench.level() is L.NONE
    assert bench.lock_level() is None


def test_lifting_the_weaker_stop_keeps_the_stronger_lock(bench: Bench) -> None:
    weak = bench.stop(PAUSE)
    bench.stop(CLOSE)
    bench.rearm(weak)
    assert (bench.level(), bench.lock_level()) == (CLOSE, CLOSE)


def test_a_rearm_is_limited_to_its_accounts(bench: Bench) -> None:
    command = bench.stop(CLOSE)
    bench.rearm(command, A)
    assert (bench.level(A), bench.level(B)) == (L.NONE, CLOSE)
    assert (bench.lock_level(A), bench.lock_level(B)) == (None, CLOSE)


@pytest.mark.parametrize(
    ("over", "match"),
    [
        ({"lock_command_id": UUID("01900000-0000-7000-8000-000000000001")}, "inconnu"),
        ({"lock_level": PAUSE}, "niveau"),
        ({"account_refs": (A, "xm-demo-z")}, "compte"),
    ],
)
def test_a_document_that_does_not_match_is_refused(bench: Bench, over: dict[str, Any], match: str) -> None:
    command = bench.stop(CLOSE, A)
    with pytest.raises(RearmRefusedError, match=match):
        bench.rearm(command, A, **over)
    assert (bench.level(), bench.lock_level()) == (CLOSE, CLOSE)


def test_signature_and_dates_are_checked(bench: Bench) -> None:
    command = bench.stop(CLOSE)
    document = bench.document(command)
    with pytest.raises(SignatureError):
        bench.switch.rearm(bench.sealed(document, Ed25519PrivateKey.generate()), KEYS)
    envelope = bench.sealed(document)
    bench.clock.advance(3601)
    with pytest.raises(DocumentRefusedError, match="expiré"):
        bench.switch.rearm(envelope, KEYS)
    assert (bench.level(), bench.lock_level()) == (CLOSE, CLOSE)


def test_a_clock_that_went_back_cannot_revive_a_document(bench: Bench) -> None:
    command = bench.stop(CLOSE)
    envelope = bench.sealed(bench.document(command))
    bench.clock.advance(7200)
    bench.stop(PAUSE)
    bench.clock.advance(-7200)
    with pytest.raises(ClockRegressionError):
        bench.switch.rearm(envelope, KEYS)
    assert bench.level() is CLOSE


def test_a_lock_set_by_the_guardian_during_the_rearm_survives(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    command = bench.stop(CLOSE)
    original = bench.switch._journal.append

    def guardian_acts(build: Any) -> Any:
        record = original(build)
        monkeypatch.setattr(bench.switch._journal, "append", original)
        bench.guardian_lock(A)
        return record

    bench.clock.advance(1)
    envelope = bench.sealed(bench.document(command))
    monkeypatch.setattr(bench.switch._journal, "append", guardian_acts)
    bench.switch.rearm(envelope, KEYS)
    assert (bench.level(A), bench.lock_level(A)) == (CLOSE, CLOSE)
    assert [c.origin for c in bench.switch.active_stops(A)] == [KillSwitchOrigin.GUARDIAN]
    assert bench.level(B) is L.NONE


def test_a_rearm_interrupted_before_the_lock_is_released_is_finished_by_the_sync(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    command = bench.stop(CLOSE)
    with monkeypatch.context() as patch:
        patch.setattr(bench.switch, "_sync_accounts", lambda: ())  # arrêt du service juste après le journal
        bench.rearm(command)
    assert bench.lock_level() is CLOSE
    bench.restart()
    assert bench.level() is CLOSE  # tant que le verrou est là, les entrées restent refusées
    bench.clock.advance(90000)  # document échu depuis, mais déjà consommé dans les temps
    assert bench.switch.sync() == ()
    assert (bench.level(), bench.lock_level()) == (L.NONE, None)


def test_only_a_signed_envelope_can_lower_anything() -> None:
    public = {name for name, _ in inspect.getmembers(KillSwitch, inspect.isfunction) if not name.startswith("_")}
    assert public == {"engage", "trigger", "rearm", "sync", "state", "active_stops"}
    parameters = inspect.signature(KillSwitch.rearm, eval_str=True).parameters
    assert parameters["envelope"].annotation is SignedEnvelope


# --- déclencheurs automatiques : pas d'arrêt répété ------------------------------------------------------------------


def trip(bench: Bench, cause: str = "TEST_CAUSE", level: KillSwitchLevel = PAUSE, **over: Any) -> tuple[str, ...]:
    bench.clock.advance(1)
    origin = over.pop("origin", KillSwitchOrigin.RISK_ENGINE)
    return bench.switch.trigger(origin=origin, cause=cause, level=level, detail="essai", **over)


def test_a_repeated_trigger_issues_one_stop(bench: Bench) -> None:
    for _ in range(3):
        assert trip(bench) == ()
    bench.restart()
    trip(bench)
    (stop,) = bench.switch.active_stops(A)
    assert (stop.origin, stop.level) == (KillSwitchOrigin.RISK_ENGINE, PAUSE)
    assert "TEST_CAUSE" in stop.reason
    assert "essai" in stop.reason


def test_another_cause_origin_or_level_is_always_a_new_stop(bench: Bench) -> None:
    trip(bench)
    trip(bench, cause="OTHER_CAUSE")
    trip(bench, level=CLOSE)
    trip(bench, origin=KillSwitchOrigin.WATCHDOG)
    assert len(bench.switch.active_stops(A)) == 4
    assert bench.level() is CLOSE


def test_a_trigger_reaches_the_accounts_not_yet_stopped(bench: Bench) -> None:
    trip(bench, account_refs=(A,))
    trip(bench, account_refs=(A, B))
    assert len(bench.switch.active_stops(A)) == 1
    assert len(bench.switch.active_stops(B)) == 1


def test_a_trigger_fires_again_after_its_stop_is_lifted(bench: Bench) -> None:
    trip(bench)
    (first,) = bench.switch.active_stops(A)
    bench.rearm(first)
    trip(bench)
    (second,) = bench.switch.active_stops(A)
    assert second.command_id != first.command_id


def test_a_repeated_trigger_still_reports_a_lock_out_of_place(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: object) -> None:
        raise PermissionError("cible tenue")

    with monkeypatch.context() as patch:
        patch.setattr(bridge_module, "_move_new", broken)
        assert trip(bench)
        assert trip(bench)  # déjà demandé, toujours pas en place : ne pas annoncer que tout va bien
    assert trip(bench) == ()
    assert bench.lock_level() is PAUSE
    assert len(bench.switch.active_stops(A)) == 1


def test_a_trigger_for_everyone_covers_an_account_added_later(bench: Bench) -> None:
    trip(bench)
    (stop,) = bench.switch.active_stops(A)
    assert stop.account_refs == ()
    bench.files["xm-demo-c"] = GuardianFiles(bench.common, 51234569)
    bench.restart()
    assert bench.level("xm-demo-c") is PAUSE


def test_an_owner_stop_never_silences_a_trigger(bench: Bench) -> None:
    bench.stop(PAUSE, reason="[TEST_CAUSE] essai")
    trip(bench)
    assert len(bench.switch.active_stops(A)) == 2


def test_a_repeated_trigger_with_a_broken_journal_issues_one_stop(bench: Bench) -> None:
    corrupt(bench.journal)
    assert trip(bench)
    trip(bench)
    assert len(bench.switch._pending) == 1
    assert bench.lock_level() is PAUSE


def test_simultaneous_triggers_issue_one_stop(bench: Bench) -> None:
    def run() -> None:
        bench.switch.trigger(origin=KillSwitchOrigin.RISK_ENGINE, cause="TEST_CAUSE", level=PAUSE)

    threads = [threading.Thread(target=run) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(bench.switch.active_stops(A)) == 1


@pytest.mark.parametrize("origin", [KillSwitchOrigin.OWNER_CLI, KillSwitchOrigin.TELEGRAM, KillSwitchOrigin.GUARDIAN])
def test_a_human_or_guardian_stop_is_never_a_trigger(bench: Bench, origin: KillSwitchOrigin) -> None:
    with pytest.raises(ValueError, match="automatique"):
        trip(bench, origin=origin)


@pytest.mark.parametrize("cause", ["", "cause libre", "minuscule", "A] autre ["])
def test_a_cause_is_a_code(bench: Bench, cause: str) -> None:
    with pytest.raises(ValueError, match="cause"):
        trip(bench, cause=cause)


def test_two_processes_adopt_a_guardian_lock_once(bench: Bench) -> None:
    bench.guardian_lock(A)
    first, second = bench.switch, bench.restart()
    lock = first._locks.read(A)
    assert lock is not None
    first._adopt(A, lock)
    second._adopt(A, lock)
    assert len(second.active_stops(A)) == 1


# --- propriétés ------------------------------------------------------------------------------------------------------


@settings(max_examples=60, deadline=None)
@given(
    steps=st.lists(
        st.tuples(st.sampled_from(["pause", "close", "guardian", "rearm", "restart", "unlink"]), st.integers(0, 5)),
        max_size=10,
    )
)
def test_the_level_is_always_the_strongest_stop_not_lifted(
    tmp_path_factory: pytest.TempPathFactory, steps: list[tuple[str, int]]
) -> None:
    bench = Bench(tmp_path_factory.mktemp("bench"))
    rank = {L.NONE: 0, PAUSE: 1, CLOSE: 2}
    active: dict[UUID, KillSwitchLevel] = {}
    for step, pick in steps:
        bench.clock.advance(2)
        if step in ("pause", "close"):
            command = bench.stop(PAUSE if step == "pause" else CLOSE)
            active[command.command_id] = command.level
        elif step == "guardian":
            bench.guardian_lock(A)
            bench.switch.sync()
            (new,) = [c for c in bench.switch.active_stops(A) if c.command_id not in active]
            active[new.command_id] = new.level
        elif step == "rearm" and active:
            stops = bench.switch.active_stops(A)
            target = stops[pick % len(stops)]
            bench.rearm(target, A)
            del active[target.command_id]
        elif step == "restart":
            bench.restart()
        elif step == "unlink":
            bench.files[A].lock_path.unlink(missing_ok=True)
            bench.switch.sync()
        expected = max(active.values(), key=rank.__getitem__, default=L.NONE)
        assert bench.level(A) is expected
        assert (bench.lock_level(A) or L.NONE) is expected
        assert {c.command_id for c in bench.switch.active_stops(A)} == set(active)


def test_simultaneous_stops_end_at_the_strongest_level(bench: Bench) -> None:
    threads = [threading.Thread(target=bench.stop, args=(level,)) for level in (PAUSE, CLOSE, PAUSE, CLOSE, PAUSE)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert (bench.level(), bench.lock_level()) == (CLOSE, CLOSE)
    assert len(bench.switch.active_stops(A)) == 5
