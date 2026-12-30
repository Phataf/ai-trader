"""Protocole 2 du gardien (ADR 0051), côté connecteur : contrôle d'entrée, battement, configuration.

Vrais fichiers dans un dossier temporaire, avec les exemples de ``tests/fixtures/guardian_protocol_2/`` (transcrits
de la source MQL5, jamais produits par un terminal). Le texte de ``since_utc`` du battement est celui que le fichier du
verrou porte, sans réécriture ; un verrou dont le texte n'est pas ``AAAA-MM-JJTHH:MM:SS``, fraction facultative, puis
``Z`` n'est pas nommé : le gardien refuserait tout le battement (``ParseUtc``).
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tests.mt5_support import AuditTrail
from traderia.core.contracts import GuardianConfig, Heartbeat, KillSwitchState
from traderia.core.contracts import guardian as contract
from traderia.core.contracts.enums import KillSwitchLevel
from traderia.core.contracts.guardian import GuardianRules
from traderia.core.ports import FixedClock
from traderia.mt5 import guardian_bridge as bridge
from traderia.mt5.entry_gate import EntryGate
from traderia.mt5.guardian_bridge import GuardianFiles, HeartbeatWriter, assess_guardian, write_config
from traderia.mt5.guardian_loop import GuardianLoop
from traderia.mt5.reconcile import OutstandingBook
from traderia.storage.chained_log import ChainIntegrityError

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "guardian_protocol_2"
LOGIN = 99000001  # celui des exemples
SHA = "0" * 64
MAGIC = 770001
STRATEGIES = frozenset({770101, 770102})
VERSION = "0.3.0"
NOW = datetime(2026, 12, 21, 14, 0, tzinfo=UTC)
A = "xm-demo-a"


def example(name: str) -> dict[str, Any]:
    loaded = json.loads((FIXTURES / f"{name}.json").read_text(encoding="ascii"))
    assert isinstance(loaded, dict)
    return loaded


class Bench:
    def __init__(self, tmp_path: Path) -> None:
        self.files = GuardianFiles(tmp_path, LOGIN)
        self.clock = FixedClock(NOW)
        self.rules = GuardianRules(qualified_ea_version=VERSION)
        self.status("status_valid")

    def status(self, name: str, **over: Any) -> None:
        """Le gardien écrit son état ; ``over`` remplace des champs de l'exemple, tels quels."""
        document = example(name) | over
        self.files.status_path.write_bytes(json.dumps(document, separators=(",", ":")).encode("ascii"))
        os.utime(self.files.status_path, (NOW.timestamp(), NOW.timestamp()))

    def problems(
        self, *, magic: int = MAGIC, rules: GuardianRules | None = None, strategies: frozenset[int] = STRATEGIES
    ) -> tuple[str, ...]:
        return assess_guardian(
            self.files,
            expected_config_sha256=SHA,
            now=NOW,
            expected_magic=magic,
            managed_magics=strategies,
            rules=self.rules if rules is None else rules,
        ).problems

    def gate(self, *, rules: GuardianRules | None = None, magic: int | None = MAGIC) -> EntryGate:
        return EntryGate(
            account_ref=A,
            files=self.files,
            expected_config_sha256=lambda: SHA,
            expected_rules=lambda: self.rules if rules is None else rules,
            guardian_magic=magic,
            managed_magics=STRATEGIES,
            outstanding=OutstandingBook(AuditTrail()),
            clock=self.clock,
        )


def test_a_guardian_that_can_close_with_the_expected_magic_and_version_leaves_no_doubt(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    assert bench.problems() == ()
    assert bench.gate()(A) == ()


def test_a_guardian_that_cannot_close_refuses_the_entry_and_names_the_flag(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    bench.status("status_cannot_close")
    problems = bench.problems()
    assert any("ne peut pas fermer" in text and "mql_trade_allowed" in text for text in problems)
    assert any("ne peut pas fermer" in text for text in bench.gate()(A))


def test_a_guardian_with_another_magic_refuses_the_entry(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    bench.status("status_other_magic")  # 770002, quand le connecteur attend 770001
    assert any("numéro magique" in text for text in bench.problems())
    assert any("numéro magique" in text for text in bench.gate()(A))


def test_a_guardian_magic_that_is_a_strategy_magic_refuses_the_entry(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    bench.status("status_valid", guardian_magic=770101)
    assert any("confondu" in text for text in bench.problems(magic=770101, strategies=STRATEGIES))


def test_another_version_than_the_qualified_one_refuses_the_entry(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    bench.status("status_other_version")  # 0.2.0, quand le mandat qualifie 0.3.0
    assert any("version" in text for text in bench.problems())


def test_a_mandate_without_a_qualified_version_allows_no_entry(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    problems = bench.problems(rules=GuardianRules())
    assert any("aucune version" in text for text in problems)
    assert any("aucune version" in text for text in bench.gate(rules=GuardianRules())(A))


def test_the_version_is_compared_to_the_mandate_never_to_a_value_written_in_the_code(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    assert bench.problems(rules=GuardianRules(qualified_ea_version="0.4.0")) != ()
    bench.status("status_other_version")  # 0.2.0
    assert bench.problems(rules=GuardianRules(qualified_ea_version="0.2.0")) == ()


def test_a_status_of_protocol_one_is_refused_and_named(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    old = {key: value for key, value in example("status_valid").items() if key not in {"can_close", "trade_flags"}}
    old = {key: value for key, value in old.items() if key != "guardian_magic"} | {"protocol": 1}
    bench.files.status_path.write_bytes(json.dumps(old, separators=(",", ":")).encode("ascii"))
    os.utime(bench.files.status_path, (NOW.timestamp(), NOW.timestamp()))
    problems = bench.problems()
    assert problems != ()
    assert any("protocole" in text for text in problems)
    assert bench.gate()(A) != ()


def test_a_position_without_a_stop_seen_by_the_guardian_refuses_the_entry(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    bench.status("status_valid", positions_open=1, positions_without_stop=1)
    assert any("sans stop" in text for text in bench.problems())


@pytest.mark.parametrize(("age", "refused"), [(60, False), (61, True)])
def test_a_heartbeat_the_guardian_sees_older_than_the_mandate_allows_refuses_the_entry(
    tmp_path: Path, age: int, refused: bool
) -> None:
    """Strictement plus ancien que ``heartbeat_stale_seconds`` du mandat (60 par défaut) ; 60 s exactement passe."""
    bench = Bench(tmp_path)
    bench.status("status_valid", heartbeat_age_seconds=age)
    assert any("battement" in text for text in bench.problems()) is refused


def test_the_stale_limit_comes_from_the_rules_in_force(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    bench.status("status_valid", heartbeat_age_seconds=20)
    tight = GuardianRules(heartbeat_stale_seconds=15, qualified_ea_version=VERSION)
    assert any("battement" in text for text in bench.problems(rules=tight))
    assert bench.problems() == ()


def test_no_refusal_names_the_account(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    bench.status("status_cannot_close", positions_without_stop=2, heartbeat_age_seconds=500)
    texts = bench.problems(rules=GuardianRules()) + bench.gate(rules=GuardianRules())(A)
    assert texts
    assert all(str(LOGIN) not in text for text in texts)


def test_the_gate_still_refuses_an_unknown_magic_before_reading_the_guardian(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    assert any("numéro magique du gardien inconnu" in text for text in bench.gate(magic=None)(A))


def test_the_gate_refuses_every_entry_when_no_mandate_is_in_force(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    gate = EntryGate(
        account_ref=A,
        files=bench.files,
        expected_config_sha256=lambda: None,
        expected_rules=lambda: None,
        guardian_magic=MAGIC,
        managed_magics=STRATEGIES,
        outstanding=OutstandingBook(AuditTrail()),
        clock=bench.clock,
    )
    assert any("mandat" in text for text in gate(A))


# --- battement ----------------------------------------------------------------------------------------------------


def beat_document(files: GuardianFiles) -> dict[str, Any]:
    loaded = json.loads(files.heartbeat_path.read_bytes())
    assert isinstance(loaded, dict)
    return loaded


def test_the_heartbeat_is_written_in_protocol_two_and_names_no_lock_by_default(tmp_path: Path) -> None:
    files = GuardianFiles(tmp_path, LOGIN)
    HeartbeatWriter(files, FixedClock(NOW)).beat("CONNECTED", KillSwitchLevel.NONE)
    document = beat_document(files)
    assert document["protocol"] == 2
    assert document["lock_seen"] is None
    assert list(document)[-1] == "lock_seen"
    assert Heartbeat.model_validate(document).lock_seen is None


def write_lock_text(files: GuardianFiles, **over: Any) -> dict[str, Any]:
    """Écrit un fichier de verrou tel que le dit ``over`` : les textes du disque sont ceux que le test choisit."""
    document = example("lock_guardian") | over
    files.lock_path.write_bytes(json.dumps(document, separators=(",", ":")).encode("ascii"))
    return document


def test_the_named_lock_of_a_guardian_lock_is_the_pair_of_the_example(tmp_path: Path) -> None:
    files = GuardianFiles(tmp_path, LOGIN)
    document = write_lock_text(files)
    known = [(document["origin"], document["since_utc"])]
    seen = bridge.named_lock(files, known)
    assert seen is not None
    assert seen.model_dump() == example("heartbeat_with_lock_seen")["lock_seen"]
    HeartbeatWriter(files, FixedClock(NOW)).beat("CONNECTED", KillSwitchLevel.CLOSE_ALL_AND_LOCK, seen)
    assert beat_document(files)["lock_seen"] == example("heartbeat_with_lock_seen")["lock_seen"]


@pytest.mark.parametrize(
    "text",
    [
        "2026-12-21T12:00:00Z",
        "2026-12-21T12:00:00.100Z",
        "2026-12-21T12:00:00.123456Z",
    ],
)
def test_the_named_lock_is_the_exact_text_of_the_disk_never_a_rewritten_one(tmp_path: Path, text: str) -> None:
    """Un instant écrit avec ou sans fraction (``.100Z``) : le texte du disque, jamais un autre."""
    files = GuardianFiles(tmp_path, LOGIN)
    write_lock_text(files, since_utc=text, origin="OWNER_CLI")
    seen = bridge.named_lock(files, [("OWNER_CLI", text)])
    assert seen is not None
    assert (seen.origin, seen.since_utc) == ("OWNER_CLI", text)
    assert json.loads(files.lock_path.read_bytes())["since_utc"] == seen.since_utc


@pytest.mark.parametrize(
    "text",
    [
        "2026-12-21T12:00:00+00:00",
        "2026-12-21T12:00:00.5+00:00",
        "2026-12-21 12:00:00Z",
        "2026-12-21T12:00:00",
        "2026-12-21T12:00Z",
        "2026-12-21T12:00:00.Z",
        " 2026-12-21T12:00:00Z",
        "2026-12-21T12:00:00Z ",
    ],
)
def test_a_lock_the_guardian_cannot_read_is_not_named_so_that_the_beat_stays_readable(
    tmp_path: Path, text: str
) -> None:
    """Un texte que ``ParseUtc`` refuse ferait rejeter tout le battement : il vieillirait, et le gardien fermerait."""
    files = GuardianFiles(tmp_path, LOGIN)
    write_lock_text(files, since_utc=text, origin="OWNER_CLI")
    assert bridge.named_lock(files, [("OWNER_CLI", text)]) is None


def test_an_origin_the_service_does_not_know_is_kept_as_written_not_as_guardian(tmp_path: Path) -> None:
    files = GuardianFiles(tmp_path, LOGIN)
    document = write_lock_text(files)
    seen = bridge.named_lock(files, [(document["origin"], document["since_utc"])])
    assert seen is not None
    assert seen.origin == "GUARDIAN-3-5000000"  # jamais « GUARDIAN » seul


def test_two_locks_of_the_same_origin_and_different_instants_never_name_the_other_one(tmp_path: Path) -> None:
    files = GuardianFiles(tmp_path, LOGIN)
    write_lock_text(files, origin="OWNER_CLI", since_utc="2026-12-21T12:00:00Z")  # celui du disque
    in_file = ("OWNER_CLI", "2026-12-21T12:00:00Z")
    other = ("OWNER_CLI", "2026-12-21T12:00:01Z")
    assert bridge.named_lock(files, [other]) is None  # le journal ne connaît que l'autre
    assert bridge.named_lock(files, []) is None
    seen = bridge.named_lock(files, [other, in_file])
    assert seen is not None
    assert seen.since_utc == "2026-12-21T12:00:00Z"  # jamais l'instant de l'autre
    only_file = bridge.named_lock(files, [in_file])
    assert only_file == seen


@pytest.mark.parametrize(
    ("on_disk", "in_journal"),
    [
        ("2026-12-21T12:00:00Z", "2026-12-21T12:00:00+00:00"),
        ("2026-12-21T12:00:00.100Z", "2026-12-21T12:00:00.1Z"),
        ("2026-12-21T12:00:00Z", "2026-12-21T12:00:00.000Z"),
        ("2026-12-21T12:00:00.123456Z", "2026-12-21T12:00:00.123456+00:00"),
    ],
)
def test_the_same_instant_written_otherwise_in_the_journal_names_nothing(
    tmp_path: Path, on_disk: str, in_journal: str
) -> None:
    """On compare des textes, au caractère près, jamais des instants : un doute ne nomme aucun verrou."""
    files = GuardianFiles(tmp_path, LOGIN)
    write_lock_text(files, origin="OWNER_CLI", since_utc=on_disk)
    assert bridge.named_lock(files, [("OWNER_CLI", in_journal)]) is None


def test_a_journal_record_without_the_raw_pair_names_nothing(tmp_path: Path) -> None:
    """Un ancien enregistrement n'a pas gardé le couple tel que lu : il ne donne aucun verrou à nommer."""
    files = GuardianFiles(tmp_path, LOGIN)
    write_lock_text(files, origin="OWNER_CLI", since_utc="2026-12-21T12:00:00Z")
    assert bridge.named_lock(files, []) is None
    assert bridge.named_lock(files, [("", "")]) is None


def test_the_same_instant_under_another_origin_is_another_lock(tmp_path: Path) -> None:
    files = GuardianFiles(tmp_path, LOGIN)
    write_lock_text(files, origin="OWNER_CLI", since_utc="2026-12-21T12:00:00Z")
    assert bridge.named_lock(files, [("OWNER_UI", "2026-12-21T12:00:00Z")]) is None


def test_a_lock_file_that_cannot_be_read_as_the_account_lock_names_nothing(tmp_path: Path) -> None:
    files = GuardianFiles(tmp_path, LOGIN)
    known = [("GUARDIAN-3-5000000", "2026-12-21T12:00:00Z")]
    assert bridge.named_lock(files, known) is None  # aucun fichier
    files.lock_path.write_bytes(b"{")
    assert bridge.named_lock(files, known) is None  # illisible
    write_lock_text(files, login=LOGIN + 1)
    assert bridge.named_lock(files, known) is None  # d'un autre compte
    write_lock_text(files, protocol=2)
    assert bridge.named_lock(files, known) is None  # hors protocole


# --- configuration -------------------------------------------------------------------------------------------------


def test_the_configuration_is_written_in_protocol_two_with_the_qualified_version(tmp_path: Path) -> None:
    files = GuardianFiles(tmp_path, LOGIN)
    config = GuardianConfig.model_validate(example("config_valid"))
    digest = write_config(files, config)
    written = files.config_path.read_bytes()
    assert written == json.dumps(example("config_valid"), separators=(",", ":")).encode("ascii")
    assert digest == hashlib.sha256(written).hexdigest()
    assert json.loads(written)["rules"]["qualified_ea_version"] == "0.3.0"


def test_a_mandate_rule_without_the_version_reaches_the_guardian_as_null(tmp_path: Path) -> None:
    files = GuardianFiles(tmp_path, LOGIN)
    config = GuardianConfig.model_validate(example("config_no_version"))
    write_config(files, config)
    assert json.loads(files.config_path.read_bytes())["rules"]["qualified_ea_version"] is None


# --- boucle ---------------------------------------------------------------------------------------------------------


class Switch:
    def state(self, account_ref: str) -> KillSwitchState | None:
        return KillSwitchState(level=KillSwitchLevel.CLOSE_ALL_AND_LOCK, since=NOW)

    def sync(self) -> tuple[str, ...]:
        return ()


def loop(files: GuardianFiles, seen: Callable[[str], contract.LockSeen | None] | None) -> GuardianLoop:
    return GuardianLoop(
        switch=Switch(),
        writers={A: HeartbeatWriter(files, FixedClock(NOW))},
        connector_state=lambda _account: "CONNECTED",
        clock=FixedClock(NOW),
        lock_seen=seen,
    )


def test_the_loop_beats_with_the_lock_its_provider_names(tmp_path: Path) -> None:
    files = GuardianFiles(tmp_path, LOGIN)
    named = contract.LockSeen(origin="OWNER_CLI", since_utc="2026-12-21T12:00:00Z")
    assert loop(files, lambda account: named if account == A else None).tick() == ()
    assert beat_document(files)["lock_seen"] == {"origin": "OWNER_CLI", "since_utc": "2026-12-21T12:00:00Z"}


def test_the_loop_names_no_lock_without_a_provider_which_is_the_safe_side(tmp_path: Path) -> None:
    files = GuardianFiles(tmp_path, LOGIN)
    assert loop(files, None).tick() == ()
    assert beat_document(files)["lock_seen"] is None
    assert beat_document(files)["kill_level"] == "CLOSE_ALL_AND_LOCK"


def test_a_provider_that_fails_does_not_stop_the_beat_and_names_no_lock(tmp_path: Path) -> None:
    def broken(_account: str) -> contract.LockSeen | None:
        raise bridge.GuardianFileError("verrou illisible")

    files = GuardianFiles(tmp_path, LOGIN)
    failures = loop(files, broken).tick()
    assert beat_document(files)["lock_seen"] is None  # le battement part quand même
    assert any("verrou illisible" in text for text in failures)


@pytest.mark.parametrize("error", [ChainIntegrityError("journal abîmé"), OSError("journal tenu")], ids=["chain", "os"])
def test_a_journal_error_in_the_provider_does_not_stop_the_beat_of_any_account(
    tmp_path: Path, error: Exception
) -> None:
    """Le fournisseur lira le journal de l'arrêt d'urgence : ses erreurs ne sont pas celles des fichiers du gardien.
    Le compte en échec bat sans verrou nommé, le suivant reçoit le sien."""
    first, second = GuardianFiles(tmp_path, LOGIN), GuardianFiles(tmp_path, LOGIN + 1)
    named = contract.LockSeen(origin="OWNER_CLI", since_utc="2026-12-21T12:00:00Z")

    def reading_the_journal(account: str) -> contract.LockSeen | None:
        if account == A:
            raise error
        return named

    failing = GuardianLoop(
        switch=Switch(),
        writers={A: HeartbeatWriter(first, FixedClock(NOW)), "xm-demo-b": HeartbeatWriter(second, FixedClock(NOW))},
        connector_state=lambda _account: "CONNECTED",
        clock=FixedClock(NOW),
        lock_seen=reading_the_journal,
    )
    failures = failing.tick()
    assert beat_document(first)["lock_seen"] is None
    assert beat_document(second)["lock_seen"] == named.model_dump()
    assert beat_document(first)["kill_level"] == "CLOSE_ALL_AND_LOCK"
    assert len(failures) == 1
    assert str(LOGIN) not in " ".join(failures)
