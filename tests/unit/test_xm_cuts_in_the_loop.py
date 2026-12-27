"""Terminal perdu, Internet coupé ou base absente : ce que le propriétaire lit, et quand (ADR 0058, § 7).

Chaque coupure a sa propre alerte. Celle des sorties qui ne se décident plus ne se tait que si aucune fermeture ne peut
être due. L'heure de chaque ligne se compte en passages : une ligne en trop, en moins ou en retard rougit ici.

Vrais : la boucle, ses étapes, les sorties et leurs alertes, la lecture du compte, la connexion, l'alerte de liaison et
le courtier factice. Fictifs : la base, la passerelle et l'envoi.

**Limite** : la connexion exige un compte de session, et ce banc de la boucle porte un autre nom. Chaque lecture est
attestée sous le premier, puis rendue sous le second ; l'alerte de liaison garde donc le premier.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal

import pytest
from structlog.testing import capture_logs

from tests.fake_broker_support import FX, fx_symbol, quote
from tests.unit.test_control_service_emergency_exits import CLOSE_ALL
from tests.unit.test_mt5_reconcile import MAGIC
from tests.unit.test_runtime_xm_exits import A, entry_of
from tests.unit.test_runtime_xm_failures import CUT, caused
from tests.unit.test_runtime_xm_steps import Case, Running
from tests.unit.test_xm_connection import ACCOUNT, FAKE, POLICY, NoJitter, ground
from traderia.control_service.xm_loop import XmState
from traderia.core.contracts import Side
from traderia.core.ports import BrokerOrderType, BrokerRequest, TradeAction
from traderia.mt5.account_reads import ReadAttestation
from traderia.mt5.fake_broker import FakeBroker
from traderia.runtime.xm_connection import DevelopmentSession, XmConnection
from traderia.runtime.xm_failures import XmFailures
from traderia.runtime.xm_reading import AccountReader
from traderia.runtime.xm_steps import XmAccountSteps, XmStepParts
from traderia.runtime.xm_watched_account import WatchedAccount
from traderia.storage.db.budget import LeaseError

pytestmark = pytest.mark.unit

NOT_DECIDED, DECIDED_AGAIN = "xm_exits.not_decided", "xm_exits.decided_again"
UNPROVEN, PROVEN_AGAIN = "xm_connection.unproven", "xm_connection.proven_again"
OVERDUE = "exit_alert.overdue"
BASE, BASE_ENDED = "base_outage.lasting", "base_outage.ended"
ENDS = {DECIDED_AGAIN, PROVEN_AGAIN, BASE_ENDED}
LOCKED = "xm_loop.entries_locked"

PASS = 2  # secondes
A_MINUTE = 30  # en passages : 60 secondes après la dernière décision
TWO_MINUTES = 61  # 120 secondes après le premier passage sans liaison
PROOF_PASSES = 7  # deux lectures vides à dix secondes d'écart, et la reprise
LONG_AFTER = 750  # 25 minutes : la pause des reconnexions finit d'abord


class Renamed(WatchedAccount):
    """La vraie pièce de liaison ; seule la preuve de lecture porte le nom de la boucle de ce banc."""

    def attest(self, epoch: int) -> ReadAttestation:
        return replace(super().attest(epoch), account_ref=A)


class Watching(XmAccountSteps):
    """Les deux surveillances à la fin de chaque passage, sans question au terminal entre elles."""

    def __init__(self, parts: XmStepParts, account: WatchedAccount) -> None:
        super().__init__(parts, account_ref=A)
        self._account = account

    def watch_exits(self, *, decided: bool) -> None:
        super().watch_exits(decided=decided)
        self._account.watch()


def never(seconds: float) -> None:
    """``pytest.fail``, pas ``AssertionError`` : la boucle rattrape toute ``Exception`` d'une étape, et l'avalerait."""
    pytest.fail(f"la connexion dort {seconds} s dans la boucle")


class Whole(Case):
    def __init__(self) -> None:
        super().__init__()
        clock, monotonic = self.bench.clock, self.bench.monotonic
        self.broker = FakeBroker(clock=clock, account=FAKE, symbols=(fx_symbol(),))
        session = DevelopmentSession(self.broker, account=ACCOUNT)
        connection = XmConnection(
            ground(self.broker, session), session, policy=POLICY, monotonic=monotonic, sleep=never, rng=NoJitter()
        )
        self.account = Renamed(session, monotonic=monotonic)
        self.reader = AccountReader(
            self.account,
            account_ref=A,
            lease=lambda: 1,
            entries=lambda: self.bench.entries,
            clock=clock,
            monotonic=monotonic,
            failures=XmFailures(account_ref=A, lease_taken=lambda: False),
        )
        exits = self.bench.exits
        exits._parts = replace(exits._parts, link_proven=lambda: self.account.link_proven)
        self.steps = Watching(replace(self.parts, verify_account=connection.prove), self.account)
        self.loop = Running(self).loop

    # --- les gestes

    def passes(self, count: int) -> dict[str, list[int]]:
        """Les lignes critiques et les fins, avec le numéro du passage qui les écrit."""
        said: defaultdict[str, list[int]] = defaultdict(list)
        for number in range(1, count + 1):
            self.bench.later(PASS)
            with capture_logs() as logs:
                self.loop.run_once()
            for line in logs:
                if line["log_level"] == "critical" or line["event"] in ENDS:
                    said[line["event"]].append(number)
        assert LOCKED not in said  # une panne imprévue, que la boucle rattrape : aucun de ces essais n'en provoque
        return dict(said)

    def believed_empty(self) -> None:
        assert self.passes(PROOF_PASSES) == {}
        assert self.loop.view.state is XmState.OPEN
        assert self.bench.exits.proven_flat

    def opens(self) -> int:
        """Une position du programme, avec son stop et son entrée connue : rien n'est à fermer, et rien ne se dit."""
        quote(self.broker, "1.10000", "1.10010")
        ticket = self.broker.inject_position(FX, Side.BUY, Decimal("0.02"), stop_loss=Decimal("1.05000"), magic=MAGIC)
        self.bench.entries = [entry_of(held) for held in self.broker.positions()]
        return ticket

    def places(self) -> None:
        """Un achat à cours limité, sous le prix : il peut s'exécuter pendant la coupure."""
        quote(self.broker, "1.10000", "1.10010")
        placed = self.broker.send(
            BrokerRequest(
                action=TradeAction.PENDING,
                symbol=FX,
                order_type=BrokerOrderType.BUY_LIMIT,
                volume=Decimal("0.01"),
                price=Decimal("1.09000"),
                stop_loss=Decimal("1.05000"),
                magic=MAGIC,
            )
        )
        assert placed.order_ticket is not None

    def tickets_due(self) -> set[int | None]:
        return {due.position_ticket for due in self.bench.due()}


@pytest.fixture
def whole(monkeypatch: pytest.MonkeyPatch) -> Whole:
    built = Whole()
    monkeypatch.setattr(built.bench, "read", built.reader.read)
    return built


# --- les coupures -----------------------------------------------------------------------------------------------------


def terminal_lost(whole: Whole) -> None:
    whole.broker.lose_terminal()
    whole.broker.refuse_connections()


def internet_cut(whole: Whole) -> None:
    whole.broker.lose_server_link()


def base_lost(whole: Whole) -> None:
    whole.fails["lease_beat"] = caused(LeaseError("liaison"), CUT)


OWN: dict[Callable[[Whole], None], tuple[str, int]] = {
    terminal_lost: (UNPROVEN, TWO_MINUTES),
    internet_cut: (UNPROVEN, TWO_MINUTES),
    base_lost: (BASE, 1),
}
CUTS = pytest.mark.parametrize("cut", OWN)


def own_alert(cut: Callable[[Whole], None]) -> dict[str, list[int]]:
    """Celle de la coupure : elle part toujours, que l'autre se taise ou non."""
    event, number = OWN[cut]
    return {event: [number]}


@CUTS
def test_an_empty_account_is_told_the_cut_and_nothing_else(whole: Whole, cut: Callable[[Whole], None]) -> None:
    whole.believed_empty()
    cut(whole)
    assert whole.passes(TWO_MINUTES) == own_alert(cut)


@CUTS
def test_an_open_position_is_told_after_a_minute(whole: Whole, cut: Callable[[Whole], None]) -> None:
    """Un arrêt d'urgence, une échéance du mandat ou un stop retiré pendant la coupure n'entreraient pas au carnet."""
    whole.believed_empty()
    whole.opens()
    assert whole.passes(2) == {} and whole.tickets_due() == set()
    cut(whole)
    assert whole.passes(TWO_MINUTES) == {NOT_DECIDED: [A_MINUTE], **own_alert(cut)}


@CUTS
def test_a_waiting_order_alone_is_told_after_a_minute(whole: Whole, cut: Callable[[Whole], None]) -> None:
    whole.believed_empty()
    whole.places()
    assert whole.passes(2) == {}
    cut(whole)
    assert whole.passes(TWO_MINUTES) == {NOT_DECIDED: [A_MINUTE], **own_alert(cut)}


@CUTS
def test_a_close_already_due_is_told_overdue_after_a_minute(whole: Whole, cut: Callable[[Whole], None]) -> None:
    """Le carnet la connaît : elle garde sa propre ligne, quelle que soit la coupure."""
    whole.believed_empty()
    held = whole.opens()
    whole.bench.stops.level = CLOSE_ALL
    whole.passes(1)
    assert whole.tickets_due() == {held}
    cut(whole)
    assert whole.passes(TWO_MINUTES) == {OVERDUE: [A_MINUTE], NOT_DECIDED: [A_MINUTE], **own_alert(cut)}


def test_a_terminal_never_reached_since_the_start_is_told_after_a_minute(whole: Whole) -> None:
    """Rien n'a encore prouvé le compte vide."""
    whole.broker.refuse_connections()
    assert whole.passes(TWO_MINUTES) == {NOT_DECIDED: [A_MINUTE], UNPROVEN: [TWO_MINUTES]}


# --- la fin -----------------------------------------------------------------------------------------------------------


def repaired(whole: Whole) -> None:
    whole.fails.clear()
    whole.broker.refuse_connections(False)
    whole.broker.restore_server_link()


@pytest.mark.parametrize(
    ("cut", "end"), [(terminal_lost, PROVEN_AGAIN), (internet_cut, PROVEN_AGAIN), (base_lost, BASE_ENDED)]
)
def test_the_end_of_a_cut_ends_both_lines_at_once(whole: Whole, cut: Callable[[Whole], None], end: str) -> None:
    """Une fois chacune, au même passage, et plus rien ensuite : un incident sans fin resterait ouvert chez le
    propriétaire. Seul un terminal perdu se fait attendre : sa reconnexion a son propre rythme."""
    whole.believed_empty()
    whole.opens()
    whole.passes(2)
    cut(whole)
    whole.passes(TWO_MINUTES)
    repaired(whole)
    said = whole.passes(LONG_AFTER)
    [back] = said[DECIDED_AGAIN]
    assert {event: numbers for event, numbers in said.items() if event in ENDS} == {DECIDED_AGAIN: [back], end: [back]}
    assert all(number < back for event, numbers in said.items() if event not in ENDS for number in numbers)
    assert back == 1 or cut is terminal_lost


def test_the_silence_never_stops_the_count(whole: Whole) -> None:
    """La liaison revient, et l'arrêt d'urgence ne se lit pas : la minute est déjà passée, la ligne part aussitôt."""
    whole.believed_empty()
    internet_cut(whole)
    assert whole.passes(A_MINUTE + 1) == {}
    whole.broker.restore_server_link()
    whole.bench.stops.level = None
    assert whole.passes(1)[NOT_DECIDED] == [1]
