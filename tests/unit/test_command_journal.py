"""Journal durable des commandes, côté Python (jalon 1.7.3) : ce que ``move`` envoie à la base, ce qu'il retente et ce
qu'il dit. La base est un double en mémoire ; les règles de la fonction SQL se prouvent dans
``tests/integration/test_pg_command_journal.py``.

- Un passage voulu porte **un** identifiant : une liaison perdue rappelle la fonction avec le même, à l'identique.
- Rien n'est relu pour conclure, un refus ne se retente jamais, et le nombre de tentatives est borné.
- Une nouvelle tentative d'écriture n'est jamais un nouvel envoi (``tests/fault/test_command_journal_faults.py``).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import DBAPIError, ProgrammingError
from structlog.testing import capture_logs

from tests.command_journal_support import (
    SETTINGS,
    A,
    Fault,
    JournalBase,
    SteppingClock,
    journal,
    lost,
    refused,
    server_error,
)
from tests.factories import NOW
from traderia.config.loading import ConfigError
from traderia.core.contracts.enums import ClockCheck, CommandStatus
from traderia.core.ports import FixedClock
from traderia.mt5.dispatch import TRANSITIONS, CommandJournal
from traderia.storage.db import roles as r
from traderia.storage.db.budget import ConnectorLease
from traderia.storage.db.command_journal import (
    CommandJournalError,
    CommandJournalSettings,
    CommandMoveRefusedError,
    MoveRefusal,
    PgCommandJournal,
    load_command_journal_settings,
)

S = CommandStatus
PENDING_TO_SENDING = (S.PENDING, S.SENDING)
SENDING_TO_FILLED = (S.SENDING, S.FILLED)
MIGRATION = Path(__file__).resolve().parents[2] / "src/traderia/storage/db/migrations/versions/0018_command_journal.py"
CONFIG = Path(__file__).resolve().parents[2] / "config" / "storage" / "command_journal.yaml"


def one(status: CommandStatus = S.PENDING) -> tuple[UUID, dict[UUID, CommandStatus]]:
    command = uuid4()
    return command, {command: status}


# --- ce que la base reçoit --------------------------------------------------------------------------------------------


def test_a_move_carries_the_lease_and_the_instant_of_the_connector() -> None:
    command, states = one()
    base = JournalBase(states)
    the_journal: CommandJournal = journal(base, clock=FixedClock(NOW + timedelta(seconds=3)))
    the_journal.move(command, *PENDING_TO_SENDING, "appel au terminal")
    (call,) = base.calls
    assert (call["command_id"], call["before"], call["after"]) == (command, "PENDING", "SENDING")
    assert call["reason"] == "appel au terminal"
    assert call["noted_at"] == NOW + timedelta(seconds=3)
    assert call["generation"] == 4
    assert isinstance(call["process_id"], UUID)
    assert isinstance(call["transition_id"], UUID)
    assert states[command] is S.SENDING


@pytest.mark.parametrize(
    ("given", "written"),
    [
        ("", "motif absent"),
        ("   \n", "motif absent"),
        ("x" * 900, "x" * 500),
        ("refus\x00 du courtier", "refus du courtier"),
    ],
    ids=["vide", "blanc", "trop-long", "caractere-refuse-par-la-base"],
)
def test_a_reason_never_makes_a_write_fail(given: str, written: str) -> None:
    command, states = one(S.SENDING)
    base = JournalBase(states)
    journal(base).move(command, S.SENDING, S.UNKNOWN, given)
    assert base.calls[0]["reason"] == written


# --- liaison perdue ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("fault", [Fault.LOST_BEFORE, Fault.LOST_AFTER])
def test_a_lost_connection_calls_again_with_the_same_identifier_and_the_same_content(fault: Fault) -> None:
    command, states = one()
    base = JournalBase(states, [fault, fault])
    journal(base, clock=SteppingClock(NOW, timedelta(milliseconds=5))).move(command, *PENDING_TO_SENDING, "appel")
    assert len(base.calls) == 3
    assert base.calls[0] == base.calls[1] == base.calls[2]
    assert base.moves == [PENDING_TO_SENDING]  # une seule écriture


def test_nothing_is_read_back_to_conclude() -> None:
    command, states = one()
    base = JournalBase(states, [Fault.LOST_AFTER])
    journal(base).move(command, *PENDING_TO_SENDING, "appel")
    others = [sql for sql in base.statements if "tia.move_command(" not in sql]
    assert others and all(sql.startswith("SET LOCAL") for sql in others)


@pytest.mark.parametrize("fault", [Fault.LOST_BEFORE, Fault.LOST_AFTER])
def test_attempts_are_bounded_and_an_unconfirmed_write_is_reported(fault: Fault) -> None:
    command, states = one(S.SENDING)
    base = JournalBase(states, [fault] * 10)
    with capture_logs() as logs, pytest.raises(CommandJournalError):
        journal(base).move(command, *SENDING_TO_FILLED, "exécuté")
    assert len(base.calls) == SETTINGS.move_attempts == 3
    (entry,) = [log for log in logs if log["event"] == "command_journal.write_unconfirmed"]
    assert entry["log_level"] == "critical"
    assert entry["command_id"] == str(command)
    assert (entry["before"], entry["after"], entry["attempts"]) == ("SENDING", "FILLED", 3)


@pytest.mark.parametrize("refusal", list(MoveRefusal))
def test_a_refusal_is_typed_and_never_retried(refusal: MoveRefusal) -> None:
    command, states = one()
    base = JournalBase(states, [refused(refusal)])
    with pytest.raises(CommandMoveRefusedError) as raised:
        journal(base).move(command, *PENDING_TO_SENDING, "appel")
    assert raised.value.refusal is refusal
    assert len(base.calls) == 1
    assert states[command] is S.PENDING


@pytest.mark.parametrize("sqlstate", ["55P03", "57014", "23514"], ids=["verrou", "delai", "contrainte"])
def test_an_error_of_the_server_is_certain_and_is_not_retried(sqlstate: str) -> None:
    """Délai dépassé ou contrainte : la transaction est annulée, rien n'est à lever d'un doute."""
    command, states = one()
    base = JournalBase(states, [server_error(sqlstate)])
    with pytest.raises(CommandJournalError) as raised:
        journal(base).move(command, *PENDING_TO_SENDING, "appel")
    assert not isinstance(raised.value, CommandMoveRefusedError)
    assert len(base.calls) == 1


def test_a_server_that_stops_is_a_lost_connection() -> None:
    command, states = one()
    base = JournalBase(states, [server_error("57P01")])  # arrêt demandé par l'administrateur
    journal(base).move(command, *PENDING_TO_SENDING, "appel")
    assert len(base.calls) == 2


def test_the_refusals_of_the_function_are_a_closed_list_with_distinct_states() -> None:
    assert set(r.COMMAND_JOURNAL_REFUSALS) == {refusal.value for refusal in MoveRefusal}
    states = list(r.COMMAND_JOURNAL_REFUSALS.values())
    assert len(set(states)) == len(states)
    assert all(state.startswith("TJ") and len(state) == 5 for state in states)  # aucune classe de PostgreSQL


def test_the_base_and_the_gateway_admit_the_same_transitions() -> None:
    """``storage`` n'importe pas ``mt5`` : la liste est recopiée pour la contrainte SQL, et comparée ici."""
    assert set(r.COMMAND_TRANSITIONS) == {(b.value, a.value) for b, targets in TRANSITIONS.items() for a in targets}
    assert len(set(r.COMMAND_TRANSITIONS)) == len(r.COMMAND_TRANSITIONS)


# --- ``SENDING`` peut-être écrit, jamais envoyé -----------------------------------------------------------------------


@pytest.mark.parametrize("fault", [Fault.LEASE_STALE, Fault.LEASE_NOT_HELD])
def test_a_sending_whose_retry_loses_the_lease_says_that_nothing_left(fault: Fault) -> None:
    """La coupure a laissé périmer le bail : le journal porte peut-être ``SENDING``, mais rien n'est parti."""
    command, states = one()
    base = JournalBase(states, [Fault.LOST_AFTER, fault])
    with capture_logs() as logs, pytest.raises(CommandJournalError):
        journal(base).move(command, *PENDING_TO_SENDING, "appel")
    (entry,) = [log for log in logs if log["event"] == "command_journal.sending_written_not_sent"]
    assert entry["log_level"] == "critical"
    assert (entry["command_id"], entry["account_ref"]) == (str(command), A)


@pytest.mark.parametrize("fault", [Fault.LEASE_STALE, Fault.LEASE_NOT_HELD])
def test_a_first_refusal_by_the_lease_leaves_no_doubt(fault: Fault) -> None:
    command, states = one()
    base = JournalBase(states, [fault])
    with capture_logs() as logs, pytest.raises(CommandMoveRefusedError):
        journal(base).move(command, *PENDING_TO_SENDING, "appel")
    assert not [log for log in logs if log["event"] == "command_journal.sending_written_not_sent"]


def test_the_function_reads_the_move_the_last_line_and_the_head_in_one_statement() -> None:
    """Trois lectures voient trois instantanés : l'ancien appel peut valider entre deux, et le rappel recevrait un refus
    « rien n'est écrit » alors que son écriture a tenu. L'entrelacement ne se rejoue pas à volonté : le texte est lu."""
    source = MIGRATION.read_text(encoding="utf-8")
    start = source.index("battement du bail périmé")
    before_writing = source[start : source.index("INSERT INTO tia.command_transitions AS t", start)]
    reads = [part for part in before_writing.split(";") if "INTO seen" in part]
    assert len(reads) == 1
    for needed in ("transition_id = p_transition_id", "max(t.seq)", "tia.command_journal_heads"):
        assert needed in reads[0]
    others = [part for part in before_writing.split(";") if " INTO " in part and "INTO seen" not in part]
    assert others == []


def test_a_journal_without_a_lease_writes_nothing_and_says_why() -> None:
    """Bail jamais pris : refus certain du même type que celui de la base, et la base n'est pas appelée."""
    command, states = one()
    base = JournalBase(states)
    without = PgCommandJournal(
        ConnectorLease(base.engine, "term-a", A, uuid4()),
        clock=FixedClock(NOW),
        settings=SETTINGS,
        clock_check=ClockCheck.UNQUALIFIED,
    )
    with pytest.raises(CommandMoveRefusedError) as refused_:
        without.move(command, *PENDING_TO_SENDING, "appel")
    assert refused_.value.refusal is MoveRefusal.LEASE_NOT_HELD
    assert (base.calls, states[command]) == ([], S.PENDING)


# --- écart d'horloge entre le poste et la base ------------------------------------------------------------------------


def moved_with_gap(gap_seconds: float, *, clock_check: ClockCheck = ClockCheck.UNQUALIFIED) -> list[dict[str, object]]:
    command, states = one()
    base = JournalBase(states, recorded=lambda: NOW + timedelta(seconds=gap_seconds))
    with capture_logs() as logs:
        journal(base, clock_check=clock_check).move(command, *PENDING_TO_SENDING, "appel")
    assert states[command] is S.SENDING  # un constat ne change jamais l'écriture
    return [dict(log) for log in logs if log["event"] == "command_journal.clock_gap"]


@pytest.mark.parametrize("gap", [0, 2, -2])
def test_a_gap_within_the_threshold_says_nothing(gap: float) -> None:
    assert moved_with_gap(gap) == []


@pytest.mark.parametrize("gap", [2.5, -2.5])
def test_a_gap_beyond_the_threshold_is_a_warning_with_its_mark(gap: float) -> None:
    (entry,) = moved_with_gap(gap)
    assert entry["log_level"] == "warning"
    assert (entry["gap_seconds"], entry["threshold_seconds"]) == (2.5, 2)
    assert (entry["clock_check"], entry["account_ref"]) == ("UNQUALIFIED", A)


def test_the_time_the_call_took_is_not_a_gap() -> None:
    """L'intervalle va d'avant à après l'appel : une attente de 20 s sur un verrou n'est pas un écart."""
    clock, (command, states) = FixedClock(NOW), one()

    def recorded() -> datetime:
        clock.advance(15)
        written_at = clock.now()
        clock.advance(5)
        return written_at

    with capture_logs() as logs:
        journal(JournalBase(states, recorded=recorded), clock=clock).move(command, *PENDING_TO_SENDING, "appel")
    assert states[command] is S.SENDING
    assert not [log for log in logs if log["event"] == "command_journal.clock_gap"]


def test_an_unqualified_clock_warns_at_once_then_once_per_period_with_the_worst_gap() -> None:
    clock = FixedClock(NOW)
    gaps, gap = {0: 5.0, 10: 9.0, 20: 4.0, 61: 3.0}, 0.0
    command, states = one()
    base = JournalBase(states, recorded=lambda: clock.now() + timedelta(seconds=gap))
    the_journal = journal(base, clock=clock)
    seen: list[tuple[int, float, int]] = []
    at = 0
    for moment, seconds in gaps.items():
        clock.advance(moment - at)
        at, gap = moment, seconds
        states[command] = S.PENDING
        with capture_logs() as logs:
            the_journal.move(command, *PENDING_TO_SENDING, "appel")
        for log in logs:
            if log["event"] == "command_journal.clock_gap":
                seen.append((moment, log["max_gap_seconds"], log["findings"]))
    assert seen == [(0, 5.0, 1), (61, 9.0, 3)]  # 10 s et 20 s : comptés, partis avec le suivant


def test_a_qualified_clock_warns_each_time() -> None:
    assert len(moved_with_gap(5, clock_check=ClockCheck.ACTIVE)) == 1
    clock, (command, states) = FixedClock(NOW), one()
    base = JournalBase(states, recorded=lambda: clock.now() + timedelta(seconds=5))
    the_journal = journal(base, clock=clock, clock_check=ClockCheck.ACTIVE)
    with capture_logs() as logs:
        for _ in range(3):
            states[command] = S.PENDING
            the_journal.move(command, *PENDING_TO_SENDING, "appel")
    assert len([log for log in logs if log["event"] == "command_journal.clock_gap"]) == 3


# --- lecture impossible -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("error", [lost(), server_error("57014"), ProgrammingError("SELECT", {}, Exception())])
def test_an_unreadable_status_is_an_error_never_a_missing_command(error: DBAPIError) -> None:
    class Broken(JournalBase):
        def execute(self, statement: object, parameters: object = None) -> object:
            raise error

    with pytest.raises(CommandJournalError):
        journal(Broken({})).status(uuid4())


# --- configuration ----------------------------------------------------------------------------------------------------


def test_the_shipped_configuration_is_the_decided_one() -> None:
    assert load_command_journal_settings(CONFIG) == SETTINGS


@pytest.mark.parametrize(
    "line",
    [
        "move_attempts: 0",
        "move_attempts: 6",
        "move_attempts: true",
        "move_attempts: '3'",
        "clock_gap_finding_seconds: 0",
        "clock_gap_finding_seconds: 61",
        "clock_gap_warning_period_seconds: 9",
        "clock_gap_warning_period_seconds: 3601",
        "expiry_sweep_period_seconds: 0",
        "expiry_sweep_period_seconds: 61",
    ],
)
def test_a_value_out_of_bounds_is_refused(tmp_path: Path, line: str) -> None:
    key = line.split(":", maxsplit=1)[0]
    kept = [text for text in CONFIG.read_text(encoding="utf-8").splitlines() if not text.startswith(f"{key}:")]
    path = tmp_path / "command_journal.yaml"
    path.write_text("\n".join([*kept, line]) + "\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_command_journal_settings(path)


def test_a_missing_file_a_missing_key_or_an_unknown_one_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "command_journal.yaml"
    with pytest.raises(ConfigError):
        load_command_journal_settings(path)  # aucune valeur par défaut en silence
    path.write_text("move_attempts: 3\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_command_journal_settings(path)
    path.write_text(CONFIG.read_text(encoding="utf-8") + "retry_forever: 1\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_command_journal_settings(path)


def test_the_settings_check_their_own_bounds() -> None:
    with pytest.raises(ValueError, match="move_attempts"):
        CommandJournalSettings(
            move_attempts=0,
            clock_gap_finding_seconds=2,
            clock_gap_warning_period_seconds=60,
            expiry_sweep_period_seconds=10,
        )
