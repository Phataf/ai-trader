"""Ce qu'une erreur annonce à la boucle XM (``runtime.xm_failures``) : tout arrêter, interrompre le passage, ou rien."""

from __future__ import annotations

import pytest
from sqlalchemy.exc import InterfaceError, OperationalError, ProgrammingError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from traderia.control.exit_book import ExitStoreError
from traderia.control_service.xm_loop import BaseLostError, Halt, ServiceHaltError, TerminalLostError
from traderia.core.ports import BrokerConnectionError, BrokerDisconnectedError, BrokerError
from traderia.mt5.attested_positions import UnprovenReadingError
from traderia.mt5.errors import AccountVerificationError, AttestationError, NotVerifiedError, WrongThreadError
from traderia.mt5.gateway import GatewayClosedError, GatewayThreadError
from traderia.mt5.quota_patience import QuotaBusyError
from traderia.mt5.rate_limit import BudgetJournalError
from traderia.runtime.xm_failures import XmFailures
from traderia.storage.db.budget import SharedBudgetUnavailableError
from traderia.storage.db.command_journal import CommandJournalError, CommandMoveRefusedError, MoveRefusal

pytestmark = pytest.mark.unit


class AnswerError(Exception):
    """L'erreur du serveur PostgreSQL, avec son code."""

    def __init__(self, sqlstate: str | None) -> None:
        super().__init__(sqlstate)
        self.sqlstate = sqlstate


def operational(sqlstate: str | None = None) -> OperationalError:
    return OperationalError("SELECT 1", {}, AnswerError(sqlstate))


def caused[E: Exception](error: E, cause: Exception) -> E:
    error.__cause__ = cause
    return error


def found(error: Exception, *, taken: bool = False) -> Exception | None:
    return XmFailures(account_ref="xm-demo-a", lease_taken=lambda: taken).interruption(error)


CUT = operational()
STATEMENT_CUT, LOCK_WAITED = operational("57014"), operational("55P03")


@pytest.mark.parametrize(
    "error",
    [
        CUT,
        operational("57P01"),
        operational("08006"),
        InterfaceError("SELECT 1", {}, AnswerError(None)),
        PoolTimeoutError(),
        caused(ExitStoreError("écriture"), CUT),
        caused(CommandJournalError("lecture"), CUT),
        caused(SharedBudgetUnavailableError("quota"), CUT),
    ],
    ids=["coupee", "arretee", "liaison", "interface", "reserve", "carnet", "journal", "quota"],
)
def test_a_connection_that_fell_is_a_lost_base(error: Exception) -> None:
    assert isinstance(found(error), BaseLostError)


@pytest.mark.parametrize(
    "error",
    [
        STATEMENT_CUT,
        LOCK_WAITED,
        caused(ExitStoreError("écriture"), LOCK_WAITED),
        caused(CommandJournalError("écriture"), STATEMENT_CUT),
        ProgrammingError("SELECT 1", {}, AnswerError("42501")),
    ],
    ids=["requete", "verrou", "carnet", "journal", "droit"],
)
def test_a_slow_or_refusing_base_only_fails_the_step(error: Exception) -> None:
    assert found(error) is None


@pytest.mark.parametrize(
    "error",
    [
        BrokerDisconnectedError("liaison"),
        BrokerConnectionError("liaison"),
        AttestationError("session renouvelée"),
        NotVerifiedError("jamais vérifié"),
        caused(UnprovenReadingError("lecture"), BrokerDisconnectedError("liaison")),
    ],
    ids=["liaison", "connexion", "session", "jamais-verifie", "cause"],
)
def test_the_terminal_or_its_verified_session_is_lost(error: Exception) -> None:
    assert isinstance(found(error), TerminalLostError)


@pytest.mark.parametrize(
    "error",
    [
        caused(SharedBudgetUnavailableError("refusé"), ProgrammingError("SELECT 1", {}, AnswerError("P0001"))),
        BudgetJournalError("journal"),
        QuotaBusyError("occupé"),
        BrokerError("refus"),
        UnprovenReadingError("marge"),
        GatewayClosedError("fermée"),
        CommandMoveRefusedError(MoveRefusal.LEASE_STALE),
        CommandMoveRefusedError(MoveRefusal.STATE_CHANGED),
    ],
    ids=["quota-refuse", "quota-local", "quota-occupe", "refus", "douteuse", "passerelle", "bail-ancien", "etat"],
)
def test_a_quota_or_an_ordinary_failure_interrupts_nothing(error: Exception) -> None:
    """Un quota absent n'accuse pas le terminal : l'appel n'a pas eu lieu."""
    assert found(error) is None


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (CommandMoveRefusedError(MoveRefusal.LEASE_NOT_HELD), Halt.LEASE_TAKEN),
        (AccountVerificationError(("autre compte",)), Halt.OTHER_ACCOUNT),
        (GatewayThreadError("fil"), Halt.TWO_THREADS),
        (WrongThreadError("fil"), Halt.TWO_THREADS),
    ],
)
def test_three_cases_stop_everything(error: Exception, reason: Halt) -> None:
    halted = found(error)
    assert isinstance(halted, ServiceHaltError) and halted.reason is reason


def test_a_lease_known_to_be_taken_wins_over_a_lost_base() -> None:
    halted = found(CUT, taken=True)
    assert isinstance(halted, ServiceHaltError) and halted.reason is Halt.LEASE_TAKEN


def test_the_worst_of_several_failures_goes_up() -> None:
    """Une panne imprévue verrouille les entrées : la perdre serait pire que finir ce passage."""
    failures = XmFailures(account_ref="xm-demo-a", lease_taken=lambda: False)
    ordinary, link, defect = CommandJournalError("lente"), BrokerDisconnectedError("liaison"), KeyError("défaut")
    assert failures.worst((ordinary, link, defect)) is defect
    assert failures.worst((ordinary, link)) is link
    assert failures.worst((ordinary,)) is ordinary
    assert failures.worst(()) is None


def raising(error: Exception) -> bool:
    raise error


def test_a_step_fails_is_interrupted_or_lets_a_defect_through() -> None:
    failures = XmFailures(account_ref="xm-demo-a", lease_taken=lambda: False)
    assert failures.done("étape", lambda: True)
    assert not failures.done("étape", lambda: raising(LOCK_WAITED))
    with pytest.raises(BaseLostError) as lost:
        failures.done("étape", lambda: raising(CUT))
    assert lost.value.__cause__ is CUT
    with pytest.raises(KeyError):
        failures.done("étape", lambda: raising(KeyError("défaut")))


def test_a_watched_call_keeps_its_own_failures() -> None:
    watched = XmFailures(account_ref="xm-demo-a", lease_taken=lambda: False).watched(raising)
    with pytest.raises(TerminalLostError):
        watched(BrokerDisconnectedError("liaison"))
    with pytest.raises(GatewayClosedError):
        watched(GatewayClosedError("fermée"))
