"""Sessions du service **simulé** : comment une session finit, et ce qui interdit la suivante.

Chaque session est un compte neuf : ses compteurs de perte partent de zéro. Un mandat signé d'avance ne suffit donc que
si la session précédente a fini de façon ordinaire. Trois fins demandent une nouvelle décision du propriétaire, un
mandat signé **et** enregistré après elles :

- **sur limite** : une règle du registre refuse toute nouvelle entrée, une fois les positions fermées ;
- **arrêt d'urgence**, même levé depuis, quel que soit le compte simulé visé ;
- **non constatée** : pas de fin écrite, position ouverte, issue inconnue, ou fin qui ne correspond pas à la base.

Rien ici ne lit une base ni un courtier : les faits sont donnés, et un fait absent refuse.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tests.factories import NOW
from tests.simulation_support import session_mandate
from tests.unit.test_risk_rules import ledger
from traderia.control.risk import rules
from traderia.control_service.simulated_session import (
    BaseFacts,
    EmergencyStop,
    EndKind,
    Session,
    SessionEnd,
    SessionJournal,
    SessionJournalError,
    SignedMandate,
    end_of_session,
    read_sessions,
    register_limits,
    start_refusals,
    to_constate,
)
from traderia.core.contracts import LossBudget, RiskLimits
from traderia.core.ports import FixedClock
from traderia.storage.audit import AuditLog

pytestmark = pytest.mark.unit

FIRST, NEXT = "sim-s01", "sim-s02"
MINUTE = timedelta(minutes=1)
ENDED = NOW - timedelta(hours=1)
STARTED = ENDED - timedelta(hours=6)
BEFORE, AFTER = STARTED - MINUTE, ENDED + MINUTE
CLOSED = BaseFacts(ledger_seq=40, open_positions=0, unsettled_commands=0)
NOTHING_LEFT: dict[str, Any] = {"ledger_seq": 40, "open_positions": 0, "resting_orders": 0, "unsettled_commands": 0}


def end(kind: EndKind = EndKind.ORDINARY, **over: Any) -> SessionEnd:
    facts: dict[str, Any] = {
        "kind": kind,
        "at": ENDED,
        "limits": (rules.RULE_LOSS_BUDGET,) if kind is EndKind.ON_LIMIT else (),
        "limits_touched": (rules.RULE_LOSS_BUDGET,) if kind is EndKind.ON_LIMIT else (),
        "ledger_seq": 40,
        "open_positions": 0,
        "resting_orders": 0,
        "unsettled_commands": 0,
    }
    facts.update(over)
    return SessionEnd(**facts)


def session(finished: SessionEnd | None, name: str = FIRST, **over: Any) -> Session:
    facts: dict[str, Any] = {
        "account_ref": name,
        "started_at": STARTED,
        "stop_requested_at": None,
        "closing": (),
        "end": finished,
    }
    facts.update(over)
    return Session(**facts)


def approved(signed_at: datetime, received_at: datetime | None = None, name: str = NEXT, **over: Any) -> SignedMandate:
    facts: dict[str, Any] = {"valid_from": STARTED - timedelta(days=1), "valid_until": NOW + timedelta(days=3)}
    facts.update(over)
    return SignedMandate(
        mandate=session_mandate(name, **facts), signed_at=signed_at, received_at=received_at or signed_at
    )


def refusals(*past: Session, name: str = NEXT, **over: Any) -> tuple[str, ...]:
    facts: dict[str, Any] = {
        "now": NOW,
        "sessions": past,
        "recorded": {item.account_ref: CLOSED for item in past},
        "stops": (),
        "mandate": approved(BEFORE, name=name),
        "accounts_with_commands": frozenset(),
    }
    facts.update(over)
    return start_refusals(name, **facts)


# --- ce qui passe -----------------------------------------------------------------------------------------------------


def test_the_very_first_session_starts_with_its_signed_mandate() -> None:
    assert refusals() == ()


def test_a_mandate_signed_in_advance_starts_after_an_ordinary_end() -> None:
    assert refusals(session(end())) == ()


@pytest.mark.parametrize("kind", [EndKind.ON_LIMIT, EndKind.NOT_CONSTATED])
def test_a_new_decision_starts_the_next_session(kind: EndKind) -> None:
    assert refusals(session(end(kind)), mandate=approved(AFTER)) == ()


# --- S1 : toute règle du registre qui refuse une entrée fait une fin « sur limite » -----------------------------------

LIMITS = RiskLimits(risk_per_trade=Decimal("0.01"))
CEILING = LIMITS.max_trades_per_day
STREAK = tuple(Decimal(1) for _ in range(LIMITS.pause_after_consecutive_losses))
LIMIT_CASES: list[tuple[str, dict[str, Any], str]] = [
    (
        "plancher de capital",
        {"unrealized_pnl": Decimal(-99), "sizing_capital": Decimal(1), "loss_budget_exhausted_at": NOW},
        rules.RULE_CAPITAL_FLOOR,
    ),
    ("budget total verrouillé", {"loss_budget_exhausted_at": NOW}, rules.RULE_LOSS_BUDGET),
    ("aucune marge sur le budget total", {"open_risk": Decimal(20)}, rules.RULE_LOSS_BUDGET),
    (
        "budget du cycle consommé",
        {"cycle_realized_pnl": Decimal(-6), "mandate_net_performance": Decimal(-6), "sizing_capital": Decimal(94)},
        rules.RULE_LOSS_BUDGET,
    ),
    ("budget total absent du registre", {"loss_budget_total": None}, rules.RULE_LOSS_BUDGET),
    ("trades du jour", {"trades_today": CEILING}, rules.RULE_TRADES_PER_DAY),
    ("pause après pertes", {"consecutive_losses": LIMITS.pause_after_consecutive_losses}, rules.RULE_LOSS_PAUSE),
    ("aucune place pour un risque", {"sizing_capital": Decimal("0")}, rules.RULE_OPEN_RISK),
]


def limits_of(over: Mapping[str, Any], last_loss_at: datetime | None = NOW - MINUTE) -> tuple[str, ...]:
    state = {"account_ref": FIRST, "mandate_id": FIRST, "loss_budget_total": Decimal(20), **over}
    mandate = session_mandate(
        FIRST, limits=LIMITS, loss_budget=LossBudget(total_usd=Decimal(20), per_cycle_usd=Decimal(5))
    )
    return register_limits(ledger=ledger(**state), mandate=mandate, last_loss_at=last_loss_at, now=NOW)


def test_a_register_without_any_reached_limit_ends_ordinarily() -> None:
    assert limits_of({}) == ()


@pytest.mark.parametrize(("what", "over", "rule"), LIMIT_CASES, ids=[case[0] for case in LIMIT_CASES])
def test_each_register_rule_makes_an_end_on_limit(what: str, over: dict[str, Any], rule: str) -> None:
    del what
    found = limits_of(over)
    assert rule in found
    closed = end_of_session(at=ENDED, limits=found, limits_touched=(), **NOTHING_LEFT)
    assert closed.kind is EndKind.ON_LIMIT
    assert closed.limits == closed.limits_touched == found  # le compte rendu de fin nomme la règle
    assert refusals(session(closed))


def test_a_pause_that_is_over_no_longer_counts() -> None:
    streak = {"consecutive_losses": LIMITS.pause_after_consecutive_losses}
    long_ago = NOW - timedelta(minutes=LIMITS.pause_minutes)
    assert limits_of(streak, last_loss_at=long_ago) == ()
    assert rules.RULE_LOSS_PAUSE in limits_of(streak, last_loss_at=None)


# --- fin d'une session ------------------------------------------------------------------------------------------------


def test_an_end_is_ordinary_only_when_everything_is_closed() -> None:
    closed = end_of_session(at=ENDED, limits=(), limits_touched=(), **NOTHING_LEFT)
    assert closed == end()


@pytest.mark.parametrize(
    "left",
    [
        {"open_positions": 1},
        {"resting_orders": 1},
        {"unsettled_commands": 1},
        {"open_positions": None},
        {"resting_orders": None},
        {"unsettled_commands": None},
        {"ledger_seq": None},
    ],
)
@pytest.mark.parametrize("limits", [(), (rules.RULE_LOSS_BUDGET,)])
def test_what_is_left_or_unread_makes_the_end_not_constated(left: dict[str, Any], limits: tuple[str, ...]) -> None:
    closed = end_of_session(at=ENDED, limits=limits, limits_touched=None, **{**NOTHING_LEFT, **left})
    assert closed.kind is EndKind.NOT_CONSTATED
    assert closed.limits == limits  # une limite atteinte reste dite


# --- ce qui interdit la session suivante ------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", [EndKind.ON_LIMIT, EndKind.NOT_CONSTATED])
@pytest.mark.parametrize(
    ("signed_at", "received_at"),
    [(BEFORE, BEFORE), (BEFORE, AFTER), (ENDED, AFTER), (AFTER, ENDED), (AFTER, BEFORE)],
)
def test_a_decision_must_be_signed_and_registered_after_the_end(
    kind: EndKind, signed_at: datetime, received_at: datetime
) -> None:
    assert refusals(session(end(kind)), mandate=approved(signed_at, received_at))


def test_the_latest_of_all_the_ends_counts() -> None:
    """Deux fins demandent une décision : un mandat signé entre les deux ne répond qu'à la première."""
    first = session(end(EndKind.ON_LIMIT, at=ENDED), "sim-s01")
    last = session(end(EndKind.ON_LIMIT, at=ENDED + 10 * MINUTE), "sim-s03")
    for past in ((first, last), (last, first)):
        assert refusals(*past, mandate=approved(AFTER))
        assert refusals(*past, mandate=approved(ENDED + 11 * MINUTE)) == ()


def test_an_ordinary_end_does_not_erase_an_earlier_limit_nor_ask_for_a_decision() -> None:
    limit = session(end(EndKind.ON_LIMIT, at=ENDED), "sim-s01")
    ordinary = session(end(at=ENDED + 10 * MINUTE), "sim-s03")
    for past in ((limit, ordinary), (ordinary, limit)):
        assert refusals(*past, mandate=approved(BEFORE))
        assert refusals(*past, mandate=approved(AFTER)) == ()


def test_a_session_without_an_end_refuses_even_a_new_mandate() -> None:
    alive_or_dead = session(None)
    assert to_constate((alive_or_dead,), {FIRST: CLOSED}) == (FIRST,)
    assert refusals(alive_or_dead, mandate=approved(NOW))


@pytest.mark.parametrize(
    "found",
    [
        None,
        replace(CLOSED, ledger_seq=41),
        replace(CLOSED, ledger_seq=39),
        replace(CLOSED, open_positions=1),
        replace(CLOSED, unsettled_commands=1),
    ],
)
@pytest.mark.parametrize("kind", [EndKind.ORDINARY, EndKind.ON_LIMIT])
def test_an_end_that_the_base_contradicts_is_not_constated(found: BaseFacts | None, kind: EndKind) -> None:
    past = session(end(kind))
    recorded = {} if found is None else {FIRST: found}
    assert to_constate((past,), recorded) == (FIRST,)
    assert refusals(past, recorded=recorded, mandate=approved(AFTER))


def test_an_end_already_recorded_as_not_constated_is_not_recorded_twice() -> None:
    past = session(end(EndKind.NOT_CONSTATED, open_positions=1))
    assert to_constate((past,), {FIRST: replace(CLOSED, open_positions=1)}) == ()


def test_an_account_that_has_already_had_a_session_never_starts_again() -> None:
    assert refusals(session(end()), name=FIRST, mandate=approved(AFTER, name=FIRST))


def test_an_account_with_a_signed_command_never_starts_again() -> None:
    assert refusals(accounts_with_commands=frozenset({NEXT}))
    assert refusals(session(end()), accounts_with_commands=frozenset({FIRST})) == ()


@pytest.mark.parametrize(
    "mandate",
    [
        None,
        approved(BEFORE, name="sim-s03"),
        approved(BEFORE, valid_until=NOW),
        approved(BEFORE, valid_from=NOW + MINUTE),
        approved(NOW + MINUTE, NOW),
        approved(NOW, NOW + MINUTE),
    ],
    ids=["absent", "autre session", "expiré", "pas encore valide", "signé dans le futur", "enregistré dans le futur"],
)
def test_the_mandate_of_this_session_must_be_in_force(mandate: SignedMandate | None) -> None:
    assert refusals(mandate=mandate)


@pytest.mark.parametrize("ahead", [{"at": NOW + MINUTE}, {"at": STARTED - MINUTE}])
def test_a_clock_that_went_back_refuses(ahead: dict[str, Any]) -> None:
    assert refusals(session(end(**ahead)), mandate=approved(BEFORE))


def test_a_start_dated_after_now_refuses() -> None:
    """Sa fin manque aussi, sinon elle serait elle-même après maintenant : c'est la raison donnée qui compte."""
    began = session(None, started_at=NOW + MINUTE)
    assert "heure antérieure à un fait déjà enregistré" in refusals(began)
    assert "heure antérieure à un fait déjà enregistré" not in refusals(replace(began, started_at=NOW))


# --- S2 : l'arrêt d'urgence suit la session suivante ------------------------------------------------------------------


@pytest.mark.parametrize("aimed", [(FIRST,), (NEXT,), ("sim-s09",), ()])
def test_an_emergency_stop_still_active_always_refuses_and_names_its_sessions(aimed: tuple[str, ...]) -> None:
    stop = EmergencyStop(at=ENDED, account_refs=aimed, lifted=False)
    lifted = EmergencyStop(at=ENDED, account_refs=("sim-s08",), lifted=True)
    said = f"arrêt d'urgence non levé : {', '.join(aimed) or 'toutes les sessions'}"
    assert said in refusals(session(end()), stops=(stop, lifted))
    assert refusals(session(end()), stops=(stop,), mandate=approved(AFTER)) == (said,)


@pytest.mark.parametrize("aimed", [(FIRST,), (NEXT,), ("sim-s09",), ()])
def test_an_emergency_stop_that_was_lifted_still_asks_for_a_new_decision(aimed: tuple[str, ...]) -> None:
    stop = EmergencyStop(at=ENDED, account_refs=aimed, lifted=True)
    assert refusals(session(end()), stops=(stop,))
    assert refusals(session(end()), stops=(stop,), mandate=approved(AFTER)) == ()


def test_unreadable_emergency_stops_refuse() -> None:
    assert refusals(stops=None)


@pytest.mark.parametrize("aimed", [("xm-demo-a",), (FIRST, "xm-demo-a")])
def test_the_stop_file_of_the_owner_computer_is_refused(aimed: tuple[str, ...]) -> None:
    foreign = EmergencyStop(at=BEFORE - MINUTE, account_refs=aimed, lifted=True)
    assert refusals(stops=(foreign,), mandate=approved(AFTER))


# --- journal des sessions ---------------------------------------------------------------------------------------------


class Written:
    """Journal d'audit réel, sur un fichier jetable."""

    def __init__(self, path: Path) -> None:
        self.clock = FixedClock(STARTED)
        self.audit = AuditLog(path, self.clock, actor="control")
        self.journal = SessionJournal(self.audit)

    def read(self) -> tuple[Session, ...]:
        return read_sessions(self.audit.events())


@pytest.fixture
def written(tmp_path: Path) -> Written:
    return Written(tmp_path / "audit.jsonl")


def test_a_whole_session_is_read_back_as_it_was_written(written: Written) -> None:
    written.journal.started(FIRST, key_id="sim-s01-0011223344556677")
    written.clock.advance(3600)
    asked = written.clock.now()
    written.journal.stop_requested(FIRST, positions=(7, 8))
    written.clock.advance(60)
    finished = end(EndKind.ON_LIMIT, at=written.clock.now())
    written.journal.ended(FIRST, finished)
    assert written.read() == (session(finished, stop_requested_at=asked, closing=(7, 8)),)


def test_the_journal_names_the_key_and_the_rule_but_no_amount(written: Written) -> None:
    written.journal.started(FIRST, key_id="sim-s01-0011223344556677")
    written.journal.ended(FIRST, end(EndKind.ON_LIMIT, at=STARTED))
    first, last = written.audit.events()
    assert first.payload == {
        "account_ref": FIRST,
        "data_origin": "SIMULATED",
        "guardian": "NOT_ASKED",
        "key_id": "sim-s01-0011223344556677",
    }
    assert last.payload["limits"] == [rules.RULE_LOSS_BUDGET]
    assert last.payload["data_origin"] == "SIMULATED"
    assert set(last.payload) == {
        "account_ref",
        "data_origin",
        "kind",
        "limits",
        "limits_touched",
        "ledger_seq",
        "open_positions",
        "resting_orders",
        "unsettled_commands",
    }


def test_an_end_recorded_later_as_not_constated_replaces_the_first_one(written: Written) -> None:
    written.journal.started(FIRST, key_id="sim-s01-0011223344556677")
    written.journal.ended(FIRST, end(at=STARTED))
    written.clock.advance(60)
    written.journal.ended(FIRST, end(EndKind.NOT_CONSTATED, at=written.clock.now(), open_positions=None))
    [read] = written.read()
    assert read.end is not None
    assert (read.end.kind, read.end.at) == (EndKind.NOT_CONSTATED, written.clock.now())


def test_other_audit_events_are_ignored(written: Written) -> None:
    written.audit.record("ORDER", "order_command.issued", payload={"command_id": "x"})
    assert written.read() == ()


@pytest.mark.parametrize(
    "wrong",
    [
        lambda journal: journal.ended(FIRST, end(at=STARTED)),
        lambda journal: journal.stop_requested(FIRST, positions=()),
        lambda journal: (journal.started(FIRST, key_id="k-1"), journal.started(FIRST, key_id="k-2")),
        lambda journal: (
            journal.started(FIRST, key_id="k-1"),
            journal.ended(FIRST, end(at=STARTED)),
            journal.ended(FIRST, end(at=STARTED)),
        ),
        lambda journal: (
            journal.started(FIRST, key_id="k-1"),
            journal.ended(FIRST, end(EndKind.NOT_CONSTATED, at=STARTED)),
            journal.ended(FIRST, end(at=STARTED)),
        ),
    ],
    ids=["fin sans début", "arrêt sans début", "deux débuts", "deux fins ordinaires", "fin après non constatée"],
)
def test_an_inconsistent_session_journal_is_refused(written: Written, wrong: Any) -> None:
    wrong(written.journal)
    with pytest.raises(SessionJournalError):
        written.read()


def test_a_start_without_its_key_is_refused(written: Written) -> None:
    written.audit.record("SYSTEM", "simulation_session.started", payload={"account_ref": FIRST})
    with pytest.raises(SessionJournalError, match="illisible"):
        written.read()


def test_an_unknown_session_event_is_refused(written: Written) -> None:
    """Session commencée et contenu d'une vraie fin : seul le nom de l'événement est inconnu."""
    written.journal.started(FIRST, key_id="sim-s01-0011223344556677")
    written.journal.ended("sim-s09", end(at=STARTED))
    [_, ended] = written.audit.events()
    written.audit.record("SYSTEM", "simulation_session.finie", payload={**ended.payload, "account_ref": FIRST})
    with pytest.raises(SessionJournalError, match="illisible"):
        read_sessions(event for event in written.audit.events() if event.payload["account_ref"] == FIRST)
