"""La vraie photographie dans la boucle entière : ce qu'elle voit en fin de passage dément « compte vide » (ADR 0058,
§ 7 et 8).

Vrais : la boucle, ses étapes, les sorties, la règle des longues coupures, le lecteur du compte, la photographie, et le
courtier factice, relu au début puis à la fin du même passage. Fictifs : la base et la passerelle.

**Limite** : la photographie exige un compte de session, et ce banc de la boucle porte un autre nom. La lecture du début
est attestée sous le premier, puis rendue sous le second.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import pytest

from tests.fake_broker_support import FX, close, fx_symbol
from tests.unit.test_runtime_xm_exits import A
from tests.unit.test_runtime_xm_failures import CUT, caused
from tests.unit.test_runtime_xm_steps import Case, Running
from tests.unit.test_xm_snapshots import ACCOUNT, STOP, Store
from traderia.control_service.xm_loop import Ended, EndKind, LoopView, XmState
from traderia.core.contracts import Side
from traderia.core.ports import (
    BrokerAccountInfo,
    BrokerOrder,
    BrokerOrderType,
    BrokerPosition,
    BrokerTerminalInfo,
    SecretValue,
)
from traderia.core.provenance import EnvironmentKind
from traderia.mt5.account_reads import AccountReads
from traderia.mt5.fake_broker import FakeAccount, FakeBroker
from traderia.mt5.quota_patience import QuotaBusyError
from traderia.mt5.timestamps import TimestampConvention, TimestampNormalizer
from traderia.runtime.xm_failures import XmFailures
from traderia.runtime.xm_reading import AccountReader
from traderia.runtime.xm_scope import open_development
from traderia.runtime.xm_snapshots import XmSnapshots
from traderia.storage.db.budget import LeaseError
from traderia.storage.db.disposable import DisposableFacts
from traderia.storage.db.records import RecordError

pytestmark = pytest.mark.unit

FLAT = Ended(kind=EndKind.FLAT)
PROOF_PASSES = 7  # deux secondes par passage : deux lectures vides à dix secondes d'écart, et la reprise
DUE = 60  # la photographie suivante


class Attested:
    account_ref = A


class Renamed:
    """Les lectures du compte de session, sous le nom que porte la boucle de ce banc."""

    def __init__(self, reads: AccountReads) -> None:
        self._reads = reads

    @property
    def session_epoch(self) -> int:
        return self._reads.session_epoch

    def terminal_info(self) -> BrokerTerminalInfo:
        return self._reads.terminal_info()

    def account_info(self) -> BrokerAccountInfo:
        return self._reads.account_info()

    def positions(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerPosition, ...]:
        return self._reads.positions(symbol=symbol, magic=magic, comment=comment)

    def open_orders(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]:
        return self._reads.open_orders(symbol=symbol, magic=magic, comment=comment)

    def attest(self, epoch: int) -> Attested:
        self._reads.attest(epoch)
        return Attested()


@dataclass
class Veil:
    """``on`` : le courtier rend une liste vide. La marge de ses positions reste utilisée."""

    on: bool = False


def nothing() -> None:
    """Rien n'arrive entre les deux lectures du passage."""


class Whole(Case):
    def __init__(self, veil: Veil) -> None:
        super().__init__()
        self.veil = veil
        self.meanwhile: Callable[[], None] = nothing  # une fois, entre la lecture du début et la photographie
        self.busy = False  # le quota refuse la photographie
        clock, monotonic = self.bench.clock, self.bench.monotonic
        self.broker = FakeBroker(
            clock=clock,
            account=FakeAccount(login=ACCOUNT.login, server=ACCOUNT.server, balance=Decimal(1000)),
            symbols=(fx_symbol(),),
        )
        self.broker.connect(ACCOUNT.login, ACCOUNT.server, SecretValue("factice"))
        self.newest: int | None = self.broker.push_tick(FX, Decimal("1.10000"), Decimal("1.10010")).time_msc
        reads = AccountReads(self.broker, account=ACCOUNT, session_epoch=lambda: 1)
        self.reader = AccountReader(
            Renamed(reads),
            account_ref=A,
            lease=lambda: 1,
            entries=lambda: self.bench.entries,
            clock=clock,
            monotonic=monotonic,
            failures=XmFailures(account_ref=A, lease_taken=lambda: False),
        )
        facts = {
            role: DisposableFacts(database="traderia_test_photo", role=role, kind=EnvironmentKind.SIMULATION)
            for role in ("tia_control", "tia_exec")
        }
        self.store = Store()
        self.snapshots = XmSnapshots(
            open_development(
                orders=self.broker,
                reads=reads,
                control=facts["tia_control"],
                execution=facts["tia_exec"],
                account=ACCOUNT,
            ),
            store=self.store,
            lease=lambda: 1,
            brief=self.quota,
            seen=self.seen,
            not_empty=self.bench.exits.not_empty,
            newest_price_msc=lambda: self.newest,
            markets_closed=lambda: False,
            normalizer=TimestampNormalizer(ACCOUNT.account_ref, TimestampConvention.UTC),
            clock=clock,
            monotonic=monotonic,
        )
        self.loop = Running(self).loop

    # --- les pièces

    def say(self, what: str) -> bool:
        if what == "market":
            happens, self.meanwhile = self.meanwhile, nothing
            happens()
        return super().say(what)

    def photograph(self) -> bool:
        return self.snapshots.write()

    @contextmanager
    def quota(self) -> Iterator[None]:
        if self.busy:
            raise QuotaBusyError("occupé")
        yield

    def seen(self) -> tuple[BrokerPosition, ...] | None:
        reading = self.bench.exits.reading
        return None if reading is None else reading.positions

    # --- les gestes

    def opens(self) -> None:
        """Une position ouverte à la main."""
        self.broker.inject_position(FX, Side.BUY, Decimal("0.02"), stop_loss=STOP)

    def one_pass(self, seconds: float = 2) -> LoopView:
        self.bench.later(seconds)
        return self.loop.run_once()

    def believed_empty(self) -> None:
        for _ in range(PROOF_PASSES):
            assert self.one_pass().ended is None
        assert self.loop.view.state is XmState.OPEN
        assert self.bench.exits.proven_flat
        assert [one.positions for one in self.store.written] == [()]

    def locks_in_a_long_outage(self) -> int:
        """Combien de fois l'arrêt « tout fermer » est posé en dix-sept minutes sans base."""
        self.fails["lease_beat"] = caused(LeaseError("liaison"), CUT)
        for _ in range(17):
            assert self.one_pass(60).state is XmState.BASE_LOST
        return self.bench.locks


@pytest.fixture
def whole(monkeypatch: pytest.MonkeyPatch) -> Whole:
    """Le voile se pose avant ``AccountReads``, qui retient les méthodes du courtier."""
    veil, shown = Veil(), FakeBroker.positions

    def positions(self: FakeBroker, **filters: Any) -> tuple[BrokerPosition, ...]:
        return () if veil.on else shown(self, **filters)

    monkeypatch.setattr(FakeBroker, "positions", positions)
    built = Whole(veil)
    monkeypatch.setattr(built.bench, "read", built.reader.read)
    return built


# --- une position ouverte entre les deux lectures du même passage -----------------------------------------------------


def listed(whole: Whole) -> None:
    whole.meanwhile = whole.opens


def listed_then_refused_by_the_base(whole: Whole) -> None:
    whole.meanwhile = whole.opens
    whole.store.error = RecordError("refusée")


def hidden_behind_its_margin(whole: Whole) -> None:
    """La liste revient vide, et une marge est utilisée."""

    def opens_unseen() -> None:
        whole.opens()
        whole.veil.on = True

    whole.meanwhile = opens_unseen


OPENED = [listed, listed_then_refused_by_the_base, hidden_behind_its_margin]


@pytest.mark.parametrize("opened", OPENED)
def test_a_long_outage_right_after_no_longer_spares_the_account(whole: Whole, opened: Callable[[Whole], None]) -> None:
    whole.believed_empty()
    opened(whole)
    whole.one_pass(DUE)
    assert whole.seen() == ()  # la lecture du début n'a rien vu
    assert whole.locks_in_a_long_outage() == 1


@pytest.mark.parametrize("opened", OPENED)
def test_a_requested_stop_does_not_end_on_that_pass(whole: Whole, opened: Callable[[Whole], None]) -> None:
    whole.believed_empty()
    whole.loop.request_stop()
    opened(whole)
    assert whole.one_pass(DUE).ended is None
    whole.veil.on = False
    [held] = whole.broker.positions()
    after = whole.one_pass()
    assert after.ended is None and after.left is not None
    assert [held.ticket in numbers for numbers in after.left.positions] == [True]


def test_the_account_is_believed_empty_again_once_nothing_contradicts_it(whole: Whole) -> None:
    whole.believed_empty()
    hidden_behind_its_margin(whole)
    whole.one_pass(DUE)
    whole.veil.on = False
    [held] = whole.broker.positions()
    assert whole.broker.send(close(held.ticket, BrokerOrderType.SELL, "0.02")).executed
    for _ in range(PROOF_PASSES):
        whole.one_pass()
    assert whole.locks_in_a_long_outage() == 0


# --- une photographie manquée qui ne dit rien du compte ---------------------------------------------------------------


def written(_whole: Whole) -> None:
    """Témoin : le compte est vide, et la photographie le dit."""


def refused_by_the_base(whole: Whole) -> None:
    whole.store.error = RecordError("refusée")


def without_price(whole: Whole) -> None:
    whole.newest = None


def without_quota(whole: Whole) -> None:
    whole.busy = True


def without_internet(whole: Whole) -> None:
    whole.meanwhile = whole.broker.lose_server_link


SILENT = [written, refused_by_the_base, without_price, without_quota, without_internet]


@pytest.mark.parametrize("missed", SILENT)
def test_a_long_outage_still_spares_an_empty_account(whole: Whole, missed: Callable[[Whole], None]) -> None:
    whole.believed_empty()
    missed(whole)
    whole.one_pass(DUE)
    assert whole.locks_in_a_long_outage() == 0


@pytest.mark.parametrize("missed", SILENT)
def test_a_requested_stop_still_ends_on_an_empty_account(whole: Whole, missed: Callable[[Whole], None]) -> None:
    whole.believed_empty()
    whole.loop.request_stop()
    missed(whole)
    assert whole.one_pass(DUE).ended == FLAT
