"""Lectures enregistrées avant d'être jugées, blocage qui survit à un arrêt (blocage durable v2.1, § 2, 3, 5 et 6).

Ports en mémoire : les verrous de base, les droits (aucun ``DELETE`` direct) et le « tout ou rien » ne se prouvent
que sur PostgreSQL, en CI, avec la migration, qui n'est pas écrite. Aucune levée d'``EVIDENCE_MISSING`` n'existe (D6).
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta

import pytest

from traderia.control.durable.readings import (
    BlockKind,
    BrokerStateReading,
    ControllerBusyError,
    ControlLoop,
    EntryRefusal,
    Evaluation,
    InMemoryReadingJournal,
    JournalFullError,
    ReadingDraft,
    ReadingEvaluationError,
    ReadingIdentity,
    ReadingProcessor,
    entry_gate,
)
from traderia.core.contracts.enums import DataOrigin

T0 = datetime(2026, 12, 15, 10, 0, 0, tzinfo=UTC)
ACCOUNT = "xm-demo-a"
IDENTITY = ReadingIdentity(session_epoch=3, machine_ref="m-01", account_ref=ACCOUNT, server="srv-expected")


class StepClock:
    """Horloge de test qui peut aussi reculer."""

    def __init__(self, start: datetime) -> None:
        self.at = start

    def now(self) -> datetime:
        return self.at

    def move(self, seconds: float) -> None:
        self.at += timedelta(seconds=seconds)


def _draft(at: datetime, *, positions: int = 0, resting: int = 0, deals: int = 0, **changes: object) -> ReadingDraft:
    draft = ReadingDraft(
        account_ref=ACCOUNT,
        identity=IDENTITY,
        data_origin=DataOrigin.SIMULATED,
        pass_started_at=at,
        pass_ended_at=at + timedelta(milliseconds=200),
        open_positions=positions,
        resting_orders=resting,
        deals_count=deals,
        payload=None,
    )
    return replace(draft, **changes)  # type: ignore[arg-type]


@dataclass
class Ledger:
    """Évaluation déterministe : un verrou de perte dès qu'une lecture porte la photographie ``"loss"``."""

    seen: list[int] = field(default_factory=list)
    failing: set[int] = field(default_factory=set)

    def __call__(self, reading: BrokerStateReading, state: object | None) -> Evaluation:
        if reading.reading_seq in self.failing:
            raise ReadingEvaluationError("caractéristiques illisibles")
        self.seen.append(reading.reading_seq)
        count = state if isinstance(state, int) else 0
        return Evaluation(state=count + 1, loss_lock=reading.body.payload == "loss")


def _setup() -> tuple[InMemoryReadingJournal, Ledger, ReadingProcessor]:
    journal = InMemoryReadingJournal()
    ledger = Ledger()
    return journal, ledger, ReadingProcessor(journal=journal, account_ref=ACCOUNT, evaluate=ledger)


def _gate(journal: InMemoryReadingJournal, now: datetime, *, memory_lock: bool = False) -> tuple[EntryRefusal, ...]:
    return entry_gate(
        journal, ACCOUNT, now=now, expected=IDENTITY, origin=DataOrigin.SIMULATED, memory_lock=memory_lock
    )


# --- Journal : numéros, ordre, preuve qu'on ne peut pas effacer ------------------------------------------------------


def test_each_reading_gets_the_next_number_without_hole() -> None:
    journal = InMemoryReadingJournal()
    seqs = [journal.publish(_draft(T0 + timedelta(seconds=i))).reading_seq for i in range(3)]
    assert seqs == [1, 2, 3]


def test_the_connector_side_has_no_way_to_delete() -> None:
    journal = InMemoryReadingJournal()
    connector = journal.connector_port()
    assert not any(name for name in dir(connector) if "delete" in name or "purge" in name or "remove" in name)


def test_readings_are_processed_in_order_and_the_state_moves_with_the_number() -> None:
    journal, ledger, processor = _setup()
    for i in range(3):
        journal.publish(_draft(T0 + timedelta(seconds=i)))
    processor.run_once()
    assert ledger.seen == [1, 2, 3]
    assert journal.processed_seq(ACCOUNT) == 3
    assert journal.state(ACCOUNT) == 3


def test_a_commit_out_of_order_is_refused() -> None:
    journal, _, _ = _setup()
    first = journal.publish(_draft(T0))
    journal.publish(_draft(T0 + timedelta(seconds=1)))
    journal.commit(ACCOUNT, first, state=1, blocks=(), keep=frozenset())
    with pytest.raises(ValueError, match="ordre"):
        journal.commit(ACCOUNT, first, state=2, blocks=(), keep=frozenset())


def test_purge_removes_processed_readings_only_and_keeps_the_evidence() -> None:
    journal, _, processor = _setup()
    journal.publish(_draft(T0))
    journal.publish(_draft(T0 + timedelta(seconds=1), payload="loss"))  # pose un verrou
    journal.publish(_draft(T0 + timedelta(seconds=2)))
    journal.lose_next_sequence(ACCOUNT)  # numéro consommé sans ligne : trou
    journal.publish(_draft(T0 + timedelta(seconds=4)))
    journal.publish(_draft(T0 + timedelta(seconds=5)))
    processor.run_once()
    journal.publish(_draft(T0 + timedelta(seconds=6)))  # non traitée
    journal.purge(ACCOUNT)
    kept = [reading.reading_seq for reading in journal.stored(ACCOUNT)]
    # 2 a posé le verrou ; 3 et 5 bordent le trou (4 manquant) ; 7 n'est pas traitée
    assert kept == [2, 3, 5, 7]


def test_after_purge_the_gate_still_reads_the_latest_reading() -> None:
    journal, _, processor = _setup()
    journal.publish(_draft(T0, payload="loss"))
    journal.publish(_draft(T0 + timedelta(seconds=1)))
    processor.run_once()
    journal.purge(ACCOUNT)
    assert [reading.reading_seq for reading in journal.stored(ACCOUNT)] == [1]
    assert _gate(journal, T0 + timedelta(seconds=2)) == (EntryRefusal.LOSS_LOCK,)


# --- Trous de preuve -------------------------------------------------------------------------------------------------


def test_a_missing_number_poses_a_durable_evidence_missing() -> None:
    journal, _, processor = _setup()
    journal.publish(_draft(T0))
    journal.lose_next_sequence(ACCOUNT)
    journal.publish(_draft(T0 + timedelta(seconds=2)))
    processor.run_once()
    [block] = journal.blocks(ACCOUNT)
    assert block.kind is BlockKind.EVIDENCE_MISSING
    assert (block.first_seq, block.last_seq) == (2, 2)
    assert EntryRefusal.EVIDENCE_MISSING in _gate(journal, T0 + timedelta(seconds=3))


@pytest.mark.parametrize(
    ("before", "after", "blocked"),
    [
        ({"positions": 1}, {"positions": 1}, True),
        ({"resting": 1}, {}, True),
        ({}, {"positions": 1}, True),
        ({"deals": 4}, {"deals": 5}, True),
        ({"deals": 4}, {"deals": 4}, False),
    ],
)
def test_a_silence_of_61_seconds_blocks_only_if_a_loss_could_have_been_born(
    before: dict[str, int], after: dict[str, int], blocked: bool
) -> None:
    journal, _, processor = _setup()
    journal.publish(_draft(T0, **before))
    journal.publish(_draft(T0 + timedelta(seconds=61.2), **after))
    processor.run_once()
    kinds = [block.kind for block in journal.blocks(ACCOUNT)]
    assert (BlockKind.EVIDENCE_MISSING in kinds) is blocked


def test_a_silence_of_59_seconds_with_a_position_does_not_block() -> None:
    journal, _, processor = _setup()
    journal.publish(_draft(T0, positions=1))
    journal.publish(_draft(T0 + timedelta(seconds=59), positions=1))
    processor.run_once()
    assert journal.blocks(ACCOUNT) == ()


def test_nothing_ever_lifts_an_evidence_missing() -> None:
    journal, _, processor = _setup()
    journal.publish(_draft(T0, positions=1))
    journal.publish(_draft(T0 + timedelta(seconds=90), positions=1))
    processor.run_once()
    for i in range(1, 30):
        journal.publish(_draft(T0 + timedelta(seconds=90 + i)))
    processor.run_once()
    assert EntryRefusal.EVIDENCE_MISSING in _gate(journal, T0 + timedelta(seconds=120))
    assert not any("lift" in name or "clear" in name or "release" in name for name in dir(journal))


# --- Porte des entrées -----------------------------------------------------------------------------------------------


def test_an_entry_is_allowed_only_on_a_recent_processed_reading() -> None:
    journal, _, processor = _setup()
    journal.publish(_draft(T0))
    assert _gate(journal, T0 + timedelta(seconds=1)) == (EntryRefusal.READINGS_BEHIND,)
    processor.run_once()
    assert _gate(journal, T0 + timedelta(seconds=1)) == ()
    assert _gate(journal, T0 + timedelta(seconds=16)) == (EntryRefusal.READINGS_BEHIND,)


def test_no_reading_at_all_refuses_entries() -> None:
    assert _gate(InMemoryReadingJournal(), T0) == (EntryRefusal.READINGS_BEHIND,)


def test_a_loss_lock_in_the_register_or_in_memory_refuses_entries() -> None:
    journal, _, processor = _setup()
    journal.publish(_draft(T0, payload="loss"))
    processor.run_once()
    assert EntryRefusal.LOSS_LOCK in _gate(journal, T0 + timedelta(seconds=1))
    clean, _, clean_processor = _setup()
    clean.publish(_draft(T0))
    clean_processor.run_once()
    assert _gate(clean, T0 + timedelta(seconds=1), memory_lock=True) == (EntryRefusal.LOSS_LOCK,)


@pytest.mark.parametrize(
    "identity",
    [
        replace(IDENTITY, session_epoch=4),
        replace(IDENTITY, machine_ref="m-02"),
        replace(IDENTITY, server="srv-other"),
        replace(IDENTITY, account_ref="xm-demo-b"),
    ],
)
def test_another_session_machine_server_or_account_refuses_entries(identity: ReadingIdentity) -> None:
    journal, _, processor = _setup()
    journal.publish(_draft(T0, identity=identity))
    processor.run_once()
    assert EntryRefusal.IDENTITY_MISMATCH in _gate(journal, T0 + timedelta(seconds=1))


def test_a_foreign_origin_refuses_entries() -> None:
    journal, _, processor = _setup()
    journal.publish(_draft(T0, data_origin=DataOrigin.EXTERNAL_HISTORICAL))
    processor.run_once()
    assert EntryRefusal.IDENTITY_MISMATCH in _gate(journal, T0 + timedelta(seconds=1))


def test_a_clock_behind_the_last_reading_refuses_entries() -> None:
    journal, _, processor = _setup()
    journal.publish(_draft(T0))
    processor.run_once()
    assert _gate(journal, T0 - timedelta(seconds=5)) == (EntryRefusal.CLOCK_BEHIND,)


# --- Lecture en retard, erreurs ---------------------------------------------------------------------------------------


def test_late_readings_update_the_register_but_only_the_last_recent_one_opens_entries() -> None:
    journal, ledger, processor = _setup()
    for i in range(5):
        journal.publish(_draft(T0 + timedelta(seconds=i * 10)))
    processor.run_once()
    assert ledger.seen == [1, 2, 3, 4, 5]
    assert _gate(journal, T0 + timedelta(seconds=45)) == ()
    assert _gate(journal, T0 + timedelta(seconds=56)) == (EntryRefusal.READINGS_BEHIND,)


def test_a_failing_reading_is_never_skipped_and_alerts_after_two_attempts() -> None:
    journal, ledger, processor = _setup()
    ledger.failing.add(2)
    for i in range(3):
        journal.publish(_draft(T0 + timedelta(seconds=i)))
    processor.run_once()
    assert journal.processed_seq(ACCOUNT) == 1
    assert processor.alerts == []
    processor.run_once()
    assert processor.alerts == ["READING_FAILING:2"]
    processor.run_once()
    assert processor.alerts == ["READING_FAILING:2"]  # une seule alerte
    assert EntryRefusal.READINGS_BEHIND in _gate(journal, T0 + timedelta(seconds=3))
    ledger.failing.clear()
    processor.run_once()
    assert ledger.seen == [1, 2, 3]


def test_the_journal_stops_publishing_after_24_hours_of_unprocessed_readings_and_deletes_nothing() -> None:
    journal = InMemoryReadingJournal()
    journal.publish(_draft(T0))
    with pytest.raises(JournalFullError):
        journal.publish(_draft(T0 + timedelta(hours=24, seconds=1)))
    assert [reading.reading_seq for reading in journal.stored(ACCOUNT)] == [1]


# --- Arrêt à chaque étape --------------------------------------------------------------------------------------------


def _restart(journal: InMemoryReadingJournal) -> tuple[Ledger, ReadingProcessor]:
    ledger = Ledger()
    return ledger, ReadingProcessor(journal=journal, account_ref=ACCOUNT, evaluate=ledger)


def test_stop_after_the_read_before_publication_shows_as_a_silence() -> None:
    journal, _, processor = _setup()
    journal.publish(_draft(T0, positions=1))
    processor.run_once()
    # la lecture de T0 + 10 s est perdue avant publication ; le connecteur repart à T0 + 75 s
    journal.publish(_draft(T0 + timedelta(seconds=75), positions=1))
    _, restarted = _restart(journal)
    restarted.run_once()
    assert EntryRefusal.EVIDENCE_MISSING in _gate(journal, T0 + timedelta(seconds=76))


@pytest.mark.parametrize("stage", ["after_publication", "after_evaluation", "during_commit"])
def test_stop_at_any_stage_makes_the_loss_lock_reappear(stage: str) -> None:
    journal, _, processor = _setup()
    journal.publish(_draft(T0))
    processor.run_once()
    journal.publish(_draft(T0 + timedelta(seconds=1), payload="loss"))
    if stage == "after_evaluation":
        Ledger()(journal.unprocessed(ACCOUNT)[0], journal.state(ACCOUNT))  # calcul fait, rien écrit
    if stage == "during_commit":
        journal.fail_next_commit(ACCOUNT)
        with pytest.raises(RuntimeError):
            processor.run_once()
        assert journal.processed_seq(ACCOUNT) == 1
        assert journal.blocks(ACCOUNT) == ()  # tout ou rien
    assert EntryRefusal.READINGS_BEHIND in _gate(journal, T0 + timedelta(seconds=2))
    _, restarted = _restart(journal)
    restarted.run_once()
    assert EntryRefusal.LOSS_LOCK in _gate(journal, T0 + timedelta(seconds=2))


def test_stop_after_the_commit_keeps_the_lock() -> None:
    journal, _, processor = _setup()
    journal.publish(_draft(T0, payload="loss"))
    processor.run_once()
    _, restarted = _restart(journal)
    restarted.run_once()
    assert [block.kind for block in journal.blocks(ACCOUNT)] == [BlockKind.LOSS_LOCK]
    assert EntryRefusal.LOSS_LOCK in _gate(journal, T0 + timedelta(seconds=1))


# --- Ordonnanceur ----------------------------------------------------------------------------------------------------


def _loop(journal: InMemoryReadingJournal, clock: StepClock, controller: str = "ctl-1") -> tuple[ControlLoop, Ledger]:
    ledger = Ledger()
    processor = ReadingProcessor(journal=journal, account_ref=ACCOUNT, evaluate=ledger)
    loop = ControlLoop(
        journal=journal,
        processor=processor,
        clock=clock,
        controller_id=controller,
        expected=IDENTITY,
        origin=DataOrigin.SIMULATED,
    )
    return loop, ledger


def test_a_second_controller_for_the_same_account_does_not_start() -> None:
    journal = InMemoryReadingJournal()
    clock = StepClock(T0)
    first, _ = _loop(journal, clock)
    first.start()
    second, _ = _loop(journal, clock, controller="ctl-2")
    with pytest.raises(ControllerBusyError):
        second.start()


def test_the_loop_catches_up_before_judging_once() -> None:
    journal = InMemoryReadingJournal()
    clock = StepClock(T0)
    loop, ledger = _loop(journal, clock)
    loop.start()
    for i in range(4):
        journal.publish(_draft(T0 + timedelta(seconds=i)))
    clock.move(4)
    judged: list[tuple[EntryRefusal, ...]] = []
    loop.tick(intent=judged.append)
    assert ledger.seen == [1, 2, 3, 4]
    assert judged == [()]


def test_the_loop_does_not_judge_while_a_reading_is_stuck() -> None:
    journal = InMemoryReadingJournal()
    clock = StepClock(T0)
    loop, ledger = _loop(journal, clock)
    loop.start()
    ledger.failing.add(1)
    journal.publish(_draft(T0))
    judged: list[tuple[EntryRefusal, ...]] = []
    loop.tick(intent=judged.append)
    assert judged == []


def test_one_alert_when_nothing_is_processed_for_60_seconds_until_recovery() -> None:
    journal = InMemoryReadingJournal()
    clock = StepClock(T0)
    loop, _ = _loop(journal, clock)
    loop.start()
    journal.publish(_draft(T0))
    loop.tick()
    clock.move(61)
    loop.tick()
    clock.move(10)
    loop.tick()
    assert loop.alerts == ["NO_READING_PROCESSED_60S"]
    journal.publish(_draft(clock.now()))
    loop.tick()
    clock.move(61)
    loop.tick()
    assert loop.alerts == ["NO_READING_PROCESSED_60S", "NO_READING_PROCESSED_60S"]


def test_a_clock_going_back_blocks_entries_until_it_passes_the_last_reading() -> None:
    journal = InMemoryReadingJournal()
    clock = StepClock(T0 + timedelta(seconds=1))
    loop, _ = _loop(journal, clock)
    loop.start()
    journal.publish(_draft(T0))
    judged: list[tuple[EntryRefusal, ...]] = []
    clock.move(-10)
    loop.tick(intent=judged.append)
    clock.move(11)
    loop.tick(intent=judged.append)
    assert judged == [(EntryRefusal.CLOCK_BEHIND,), ()]
