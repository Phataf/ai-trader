"""Un compte cru vide ne l'est plus dès qu'une lecture le contredit, au début ou à la fin d'un passage (ADR 0058, § 7).

Deux choses en dépendent : la fin d'un arrêt demandé, et la règle des longues coupures de la base, qui épargne un compte
vide. Vrais : la boucle, ses étapes, les sorties, les deux preuves du compte vide. Fictifs : le courtier, la base et la
photographie, qui relit le compte en fin de passage et dit aux sorties ce qu'elle a vu.
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal

import pytest

from tests.unit.test_mt5_reconcile import order
from tests.unit.test_runtime_xm_exits import BY_HAND, OURS, A
from tests.unit.test_runtime_xm_reading import Account
from tests.unit.test_runtime_xm_steps import Case, Running
from traderia.control_service.xm_loop import BaseLostError, Ended, EndKind, XmState
from traderia.core.ports import BrokerDisconnectedError, BrokerPosition
from traderia.mt5.attested_positions import UnprovenReadingError
from traderia.mt5.quota_patience import QuotaBusyError
from traderia.runtime.xm_failures import XmFailures
from traderia.runtime.xm_reading import AccountReader, UnprovenListError
from traderia.storage.db.command_journal import CommandJournalError

pytestmark = pytest.mark.unit

FLAT = Ended(kind=EndKind.FLAT)
PROOF_PASSES = 6  # deux secondes par passage : la seconde lecture vient dix secondes après la première
WAITING = [None] * (PROOF_PASSES - 1)


class Photographed(Case):
    """Un compte sans position. ``seen`` et ``contradicted`` : ce que la photographie trouve en relisant le compte."""

    def __init__(self) -> None:
        self.seen: tuple[BrokerPosition, ...] = ()
        self.contradicted = False
        super().__init__()
        self.bench.held = ()
        self.loop = Running(self).loop

    def photograph(self) -> bool:
        if self.contradicted:
            self.bench.exits.not_empty()
            raise UnprovenReadingError("aucune position, mais une marge utilisée")
        if self.seen:
            self.bench.exits.not_empty()
        return super().photograph()

    def one_pass(self) -> Ended | None:
        self.bench.later(2)
        return self.loop.run_once().ended

    def passes(self, count: int) -> list[Ended | None]:
        return [self.one_pass() for _ in range(count)]

    def believed_empty(self) -> None:
        assert self.passes(PROOF_PASSES + 1) == [None] * (PROOF_PASSES + 1)
        assert self.loop.view.state is XmState.OPEN
        assert self.bench.exits.proven_flat

    def locks_in_a_long_outage(self) -> int:
        """Combien de fois l'arrêt « tout fermer » est posé en dix-sept minutes sans base."""
        self.fails["lease_beat"] = BaseLostError("liaison")
        for _ in range(17):
            self.bench.later(60)
            assert self.loop.run_once().state is XmState.BASE_LOST
        return self.bench.locks


@pytest.fixture
def account() -> Photographed:
    return Photographed()


# --- ce qui contredit « vide » ----------------------------------------------------------------------------------------


def contradicted_at_the_end(account: Photographed) -> None:
    account.contradicted = True


def position_at_the_end(account: Photographed) -> None:
    account.seen = (BY_HAND,)


def contradicted_at_the_start(account: Photographed) -> None:
    account.bench.read_error = UnprovenListError("aucune position, mais une marge utilisée")


def position_at_the_start(account: Photographed) -> None:
    """Une autre étape échoue : le passage n'est pas réussi."""
    account.bench.held = (BY_HAND,)
    account.fails["register"] = CommandJournalError("lente")


def order_at_the_start(account: Photographed) -> None:
    account.bench.orders = (order(77, done=False),)
    account.fails["register"] = CommandJournalError("lente")


def position_then_no_terminal(account: Photographed) -> None:
    """La liste montrait une position, puis le terminal s'est perdu avant la fin de la lecture."""
    error = UnprovenListError("une position vue, lecture interrompue")
    error.__cause__ = BrokerDisconnectedError("terminal")
    account.bench.read_error = error


def unforeseen_at_the_start(account: Photographed) -> None:
    """Nul ne sait ce que la liste montrait avant cette panne."""
    account.bench.read_error = KeyError("défaut")


AT_THE_END = [contradicted_at_the_end, position_at_the_end]
AT_THE_START = [
    contradicted_at_the_start,
    position_at_the_start,
    order_at_the_start,
    position_then_no_terminal,
    unforeseen_at_the_start,
]
SOME_PASSES = 3  # rien ne se corrige tout seul au passage suivant


@pytest.mark.parametrize("doubt", [*AT_THE_END, *AT_THE_START])
def test_a_long_outage_no_longer_spares_the_account(
    account: Photographed, doubt: Callable[[Photographed], None]
) -> None:
    account.believed_empty()
    doubt(account)
    account.passes(SOME_PASSES)
    assert account.locks_in_a_long_outage() == 1


@pytest.mark.parametrize("doubt", AT_THE_END)
def test_a_first_empty_reading_already_contradicted_is_not_believed(
    account: Photographed, doubt: Callable[[Photographed], None]
) -> None:
    account.bench.held = (OURS,)
    account.passes(3)
    account.bench.held = ()
    doubt(account)
    account.one_pass()
    assert account.locks_in_a_long_outage() == 1


def test_the_true_reading_says_it_through_the_whole_loop(
    account: Photographed, monkeypatch: pytest.MonkeyPatch
) -> None:
    terminal = Account()
    terminal.held, terminal.resting, terminal.margin = (), (), Decimal(0)
    reader = AccountReader(
        terminal,
        account_ref=A,
        lease=lambda: 1,
        entries=tuple,
        clock=account.bench.clock,
        monotonic=account.bench.monotonic,
        failures=XmFailures(account_ref=A, lease_taken=lambda: False),
    )
    monkeypatch.setattr(account.bench, "read", reader.read)
    account.believed_empty()
    terminal.margin = Decimal(20)
    account.passes(SOME_PASSES)
    assert account.locks_in_a_long_outage() == 1


@pytest.mark.parametrize("doubt", AT_THE_END)
def test_a_stop_waits_for_two_readings_that_nothing_contradicts(
    account: Photographed, doubt: Callable[[Photographed], None]
) -> None:
    account.believed_empty()
    account.loop.request_stop()
    doubt(account)
    assert account.passes(2 * PROOF_PASSES) == [None] * (2 * PROOF_PASSES)
    account.contradicted, account.seen = False, ()
    assert account.passes(PROOF_PASSES) == [*WAITING, FLAT]


def test_a_stop_waits_for_two_readings_after_a_lost_terminal(account: Photographed) -> None:
    """Relié de nouveau, il peut rendre une liste vide avant d'avoir tout reçu."""
    account.believed_empty()
    account.loop.request_stop()
    account.bench.read_error = BrokerDisconnectedError("terminal")
    assert account.one_pass() is None
    account.bench.read_error = None
    assert account.passes(PROOF_PASSES) == [*WAITING, FLAT]


@pytest.mark.parametrize("doubt", [*AT_THE_END, contradicted_at_the_start])
def test_the_account_is_believed_empty_again_after_whole_passes(
    account: Photographed, doubt: Callable[[Photographed], None]
) -> None:
    account.believed_empty()
    doubt(account)
    account.passes(SOME_PASSES)
    account.contradicted, account.seen, account.bench.read_error = False, (), None
    account.believed_empty()
    assert account.locks_in_a_long_outage() == 0


# --- ce qui ne dit rien du compte -------------------------------------------------------------------------------------


def nothing(_account: Photographed) -> None:
    """Témoin."""


def not_written(account: Photographed) -> None:
    account.fails["snapshot"] = CommandJournalError("refusée")


def no_price(account: Photographed) -> None:
    account.answers["snapshot"] = False


def no_quota(account: Photographed) -> None:
    account.fails["snapshot"] = QuotaBusyError("occupé")


def link_down_before_the_list(account: Photographed) -> None:
    account.fails["snapshot"] = UnprovenReadingError("terminal sans liaison au serveur")


def link_down_at_the_start(account: Photographed) -> None:
    account.bench.read_error = UnprovenReadingError("terminal sans liaison au serveur")


def no_quota_at_the_start(account: Photographed) -> None:
    account.bench.read_error = QuotaBusyError("occupé")


def no_base_at_the_start(account: Photographed) -> None:
    account.bench.read_error = BaseLostError("liaison")


def no_terminal_at_the_start(account: Photographed) -> None:
    account.bench.read_error = BrokerDisconnectedError("terminal")


SILENT_AT_THE_START = [link_down_at_the_start, no_quota_at_the_start, no_base_at_the_start, no_terminal_at_the_start]


SILENT_AT_THE_END = [nothing, not_written, no_price, no_quota, link_down_before_the_list]


@pytest.mark.parametrize("trouble", [*SILENT_AT_THE_END, *SILENT_AT_THE_START])
def test_a_long_outage_still_spares_an_account_that_nothing_contradicts(
    account: Photographed, trouble: Callable[[Photographed], None]
) -> None:
    """Sinon, une simple panne poserait un arrêt d'urgence que seul le propriétaire lève."""
    account.believed_empty()
    trouble(account)
    account.passes(SOME_PASSES)
    assert account.locks_in_a_long_outage() == 0


@pytest.mark.parametrize("trouble", SILENT_AT_THE_END)
def test_a_stop_still_ends_when_nothing_contradicts_the_account(
    account: Photographed, trouble: Callable[[Photographed], None]
) -> None:
    account.believed_empty()
    account.loop.request_stop()
    trouble(account)
    assert account.one_pass() == FLAT
