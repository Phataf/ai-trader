"""Les faits du courtier pour juger une entrée XM (ADR 0058, § 5 et 8).

La passe est celle de la simulation. Ce qui est propre à XM se prouve ici, jamais sur le seul courtier factice :

- **les faits tiennent dans le bloc bref**, avec le vrai limiteur, le vrai ``config/compliance.yaml`` et la vraie
  ``QuotaPatience`` ; quota occupé, rien n'est jugé et l'intention attend ;
- ce qui se lit d'avance garde son heure, ne vaut que dans sa session, et une lecture ratée ne laisse rien ;
- une lecture faite pour l'entrée seule, ratée, est un fait manquant : la session reste, la fermeture due part ;
- tout ce qui juge le terminal le juge encore, et la passe finit par relire le compte : une session renouvelée ou un
  autre compte ne rend aucun fait ;
- aucune lecture n'échappe à ``Interruptions``, fonctions reçues comprises : sans elle, une coupure passerait pour un
  simple fait manquant.

Vrais : l'adaptateur, le limiteur, la patience, la garde des prix, la lecture vérifiée du compte, le lecteur des faits.
Fictif : le paquet MetaTrader5. Ses appels ne durent rien : c'est le cas où le quota fait attendre le plus.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext, suppress
from datetime import timedelta
from decimal import Decimal
from typing import Any, NoReturn
from uuid import UUID

import pytest
from structlog.testing import capture_logs

from tests.command_journal_support import lost
from tests.fake_broker_support import COMMENT, FX, GOLD, PASSWORD, START, fx_symbol, gold_symbol, quote
from tests.mt5_support import FakeTime, demo_config, make_adapter, policy
from tests.simulation_support import SESSION, session_account
from tests.unit.test_runtime_exit_sending import Bench
from traderia.control_service.ports import BrokerFacts, BrokerFactsPort
from traderia.control_service.xm_loop import BaseLostError, TerminalLostError
from traderia.control_service.xm_symbol_turns import SymbolTurns
from traderia.core.contracts import AccountSnapshot, DataOrigin, ServerClockSample
from traderia.core.contracts.enums import RequestCategory, Side
from traderia.core.ports import (
    BrokerDisconnectedError,
    BrokerError,
    BrokerSymbolError,
    BrokerSymbolInfo,
    BrokerTick,
    DealReasonRaw,
    FixedClock,
)
from traderia.mt5.account_reads import AccountChangedError, AccountReads
from traderia.mt5.errors import AttestationError, Mt5LastError
from traderia.mt5.fake_broker import FakeAccount, FakeBroker
from traderia.mt5.quota_patience import BRIEF, QuotaBusyError, QuotaPatience
from traderia.mt5.timestamps import TimestampConvention, TimestampNormalizer
from traderia.runtime.broker import FactsSource
from traderia.runtime.xm_facts import FactsNotReadyError, Prepared, XmFacts
from traderia.runtime.xm_failures import XmFailures
from traderia.runtime.xm_intents import Interruptions
from traderia.runtime.xm_prices import GuardedPrices

pytestmark = pytest.mark.unit

ACCOUNT = session_account()
FAILED = int(Mt5LastError.RES_E_INTERNAL_FAIL_RECEIVE)
THIRD = "TESTFX3"
MORE = ("TESTFX4", "TESTFX5", "TESTFX6")
AHEAD = ["symbol_info_tick", "symbol_info", "order_calc_margin"]
FOR_AN_ENTRY = [*AHEAD, "history_deals_get"]
JUDGES = ["positions_get", "account_info", "terminal_info"]
LIMITS = policy()
SECOND = timedelta(seconds=LIMITS.price_polling_min_interval_seconds)
INFO = RequestCategory.INFO
ORDINARY = LIMITS.ordinary_per_minute(INFO)  # sans la réserve des sorties
JUDGED = 8  # places déjà prises quand une intention est prête : trois d'avance, puis cinq pour la passe
LIMIT = timedelta(seconds=30)
READY, READING = Prepared.READY, Prepared.READING
READS = [
    "open_orders",
    "account_info",
    "terminal_info",
    "positions",
    "history_deals",
    "last_tick",
    "symbol_info",
    "calc_margin",
]
"""Toutes celles de la passe. Un essai les compare à ``FactsSource``."""


class PatientTime(FakeTime):
    """Chaque attente du limiteur passe par la vraie ``QuotaPatience``, comme dans le service."""

    def __init__(self) -> None:
        super().__init__()
        self.patience = QuotaPatience(super().sleep)

    def sleep(self, seconds: float) -> None:
        self.patience(seconds)


class Desk:
    """Un compte avec une position ouverte et des prix. ``meanwhile`` : ce qui arrive pendant la passe. ``priced`` : le
    prix de chaque symbole s'est déjà lu une fois ; sinon, sa première lecture attend une seconde."""

    def __init__(self, *, priced: bool = True) -> None:
        self.wall = FixedClock(START)
        self.time = PatientTime()
        symbols = (fx_symbol(), gold_symbol(), *(fx_symbol(name=name) for name in (THIRD, *MORE)))
        self.fake = FakeBroker(
            clock=self.wall,
            account=FakeAccount(login=ACCOUNT.login, server=ACCOUNT.server, balance=Decimal(1000)),
            symbols=symbols,
        )
        config = demo_config(login=ACCOUNT.login, server=ACCOUNT.server)
        self.adapter, self.sim, _ = make_adapter(self.fake, config=config, time=self.time)
        self.adapter.connect(ACCOUNT.login, ACCOUNT.server, PASSWORD)
        self.quote_all()
        self.ticket = self.fake.inject_position(FX, Side.BUY, Decimal("0.10"))
        self.epoch = self.adapter.session_epoch
        self.reads = AccountReads(self.adapter, account=ACCOUNT, session_epoch=self._epoch)
        self.watch = Interruptions(XmFailures(account_ref=SESSION, lease_taken=lambda: False))
        self.meanwhile: Callable[[], None] = lambda: None
        self.resolve: Callable[[str], UUID | None] = lambda _comment: None
        self.others: Callable[[frozenset[str]], tuple[AccountSnapshot, ...]] = lambda _others: ()
        self.held_symbols = frozenset({FX})
        self.brief: list[list[str]] = []  # les appels au terminal faits dans chaque bloc
        self.for_entry: list[list[str]] = []
        self.waited: list[float] = []  # ce que le quota a fait attendre dans chaque bloc bref
        self.together = False
        self.renewals = 0  # une session renouvelée, sans le temps que prend une vraie reconnexion
        self.prices = GuardedPrices(
            self.reads, account_ref=SESSION, brief=self._price_block, monotonic=self.time.monotonic
        )
        self.facts = XmFacts(
            self.reads,
            watch=self.watch,
            brief=self._brief,
            entry_reads=lambda: self._block(self.for_entry, self.adapter.entry_reads()),
            prices=self.prices,
            price_interval=SECOND,
            turns=SymbolTurns(limit=LIMIT, reading=BRIEF, judging=BRIEF, most=5, monotonic=self.time.monotonic),
            held=lambda: self.held_symbols,
            clock=self.wall,
            normalizer=TimestampNormalizer(SESSION, TimestampConvention.UTC),
            resolve_command=self._resolve,
            guardian_magic=None,
            server_clock=self._server_clock,
            other_accounts=self._others,
        )
        for symbol in symbols if priced else ():
            self.adapter._limiter.acquire(RequestCategory.PRICE_POLL, symbol.info.name)
        self.wait(60)
        self.sim.calls.clear()

    def quote_all(self) -> None:
        for name in (FX, THIRD, *MORE):
            quote(self.fake, "1.10000", "1.10010", name)
        quote(self.fake, "1900.00", "1900.10", GOLD)

    def wait(self, seconds: float) -> None:
        self.wall.advance(seconds)
        self.time.now += seconds

    def _epoch(self) -> int:
        return self.adapter.session_epoch + self.renewals if self.adapter.session_open else 0

    def _resolve(self, comment: str) -> UUID | None:
        """Celui du moment : un essai change ``resolve`` après la construction."""
        return self.resolve(comment)

    def _others(self, others: frozenset[str]) -> tuple[AccountSnapshot, ...]:
        return self.others(others)

    def _server_clock(self) -> ServerClockSample | None:
        self.meanwhile()
        return None

    def _price_block(self) -> AbstractContextManager[None]:
        """Comme l'assemblage : dans le bloc bref d'une passe, la garde des prix n'en ouvre pas un second."""
        return nullcontext() if self.together else self.time.patience.brief()

    @contextmanager
    def _brief(self) -> Iterator[None]:
        slept = len(self.time.sleeps)
        self.together = True
        try:
            with self._block(self.brief, self.time.patience.brief()):
                yield
        finally:
            self.together = False
            self.waited.append(sum(self.time.sleeps[slept:]))

    @contextmanager
    def _block(self, seen: list[list[str]], inner: AbstractContextManager[None]) -> Iterator[None]:
        begun = len(self.sim.calls)
        try:
            with inner:
                yield
        finally:
            seen.append(self.sim.calls[begun:])

    def loop(self) -> None:
        """Les lectures qu'une boucle fait à chaque passage, avant l'étape des intentions."""
        for read in (self.reads.account_info, self.reads.positions, self.reads.open_orders):
            read()
        for again in (self.reads.account_info, self.reads.terminal_info, self.reads.account_info):
            again()

    def ahead(self, *symbols: str) -> None:
        """Relit d'avance ces symboles, un par passage."""
        for symbol in symbols:
            assert self.facts.prepare(symbol) is READING

    def read(self, symbol: str = FX, others: frozenset[str] = frozenset()) -> BrokerFacts:
        """Tout ce qu'une intention demande : préparer, lire, puis répondre au juge."""
        self.watch.begin()
        self.facts.prepare(symbol)
        self.facts.prepare(symbol)
        return self.facts.broker_facts(SESSION, symbol, others)

    @property
    def held(self) -> bool:
        return self.adapter.session_open and self.adapter.session_epoch == self.epoch


@pytest.fixture
def desk() -> Desk:
    return Desk()


def complete(facts: BrokerFacts, *symbols: str) -> bool:
    whole = {name for name, one in (facts.symbols or {}).items() if one.spec and one.tick and one.margins}
    return set(symbols) <= whole and None not in (facts.account, facts.resting, facts.deals)


# --- une passe calme --------------------------------------------------------------------------------------------------


def test_a_calm_pass_brings_every_fact(desk: Desk) -> None:
    port: BrokerFactsPort = desk.facts
    desk.ahead(FX)
    assert desk.facts.prepare(FX) is READY
    facts = port.broker_facts(SESSION, FX, frozenset())
    assert complete(facts, FX) and facts.account is not None and facts.symbols is not None
    assert (facts.account.account_ref, facts.account.data_origin) == (SESSION, DataOrigin.SIMULATED)
    assert [one.position_ticket for one in facts.account.positions] == [desk.ticket]
    margins = facts.symbols[FX].margins
    assert margins is not None and set(margins) == {Side.BUY, Side.SELL} and desk.watch.worst() is None


def test_the_judge_receives_what_was_read_before_the_intent_was_taken(desk: Desk) -> None:
    desk.ahead(FX)
    assert desk.facts.prepare(FX) is READY
    asked = len(desk.sim.calls)
    assert complete(desk.facts.broker_facts(SESSION, FX, frozenset()), FX) and len(desk.sim.calls) == asked


def test_what_was_read_serves_only_once(desk: Desk) -> None:
    desk.ahead(FX)
    assert desk.facts.prepare(FX) is READY
    desk.facts.broker_facts(SESSION, FX, frozenset())
    with pytest.raises(FactsNotReadyError):
        desk.facts.broker_facts(SESSION, FX, frozenset())


def test_what_was_read_is_gone_once_the_step_is_over(desk: Desk) -> None:
    """L'intention a pu être refusée avant le juge : rien ne reste pour la suivante."""
    desk.ahead(FX)
    assert desk.facts.prepare(FX) is READY
    desk.facts.drop()
    with pytest.raises(FactsNotReadyError):
        desk.facts.broker_facts(SESSION, FX, frozenset())


def test_the_facts_of_one_symbol_never_serve_another(desk: Desk) -> None:
    desk.ahead(FX)
    assert desk.facts.prepare(FX) is READY
    asked = len(desk.sim.calls)
    with pytest.raises(FactsNotReadyError):
        desk.facts.broker_facts(SESSION, GOLD, frozenset())
    assert len(desk.sim.calls) == asked


def test_the_whole_pass_waits_in_one_brief_block_and_ends_with_the_account(desk: Desk) -> None:
    desk.ahead(FX)
    desk.brief.clear()
    desk.sim.calls.clear()
    desk.facts.prepare(FX)
    assert desk.brief == [desk.sim.calls] and desk.sim.calls[-1] == "account_info"
    assert desk.sim.calls.count("account_info") == 2


def test_the_entry_block_holds_only_what_an_entry_alone_needs(desk: Desk) -> None:
    desk.ahead(FX)
    assert [set(held) for held in desk.for_entry] == [set(AHEAD)]
    desk.sim.calls.clear()
    desk.wait(2)
    desk.facts.prepare(FX)
    assert desk.for_entry[1:] == [["history_deals_get", "symbol_info_tick"]]
    before = desk.sim.calls[: desk.sim.calls.index("history_deals_get")]
    assert set(before) == {"orders_get", *JUDGES}


# --- le quota ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("symbols", [(FX,), (FX, GOLD, THIRD), (FX, GOLD, THIRD, *MORE[:2])], ids=len)
def test_an_intent_is_judged_beside_a_loop_that_has_run_for_minutes(symbols: tuple[str, ...], desk: Desk) -> None:
    """Six lectures par passage, deux secondes entre deux passages : la boucle prend déjà presque tout le quota de la
    minute. L'intention est jugée avant que les premiers faits ne vieillissent, et aucun bloc ne dépasse sa limite."""
    desk.held_symbols = frozenset(symbols)
    for name in symbols[1:]:
        desk.fake.inject_position(name, Side.BUY, Decimal("0.01"))
    for _ in range(60):
        desk.loop()
        desk.wait(2)
    passes = 0
    while desk.facts.prepare(FX) is not READY:
        passes += 1
        assert passes < 15
        desk.wait(2)
        desk.quote_all()
        desk.loop()
    assert complete(desk.facts.broker_facts(SESSION, FX, frozenset()), *symbols)
    assert max(desk.waited) <= BRIEF.total_seconds()


@pytest.mark.parametrize("leaving", range(3, 8))
def test_a_busy_quota_leaves_the_intent_waiting_and_tells_no_false_cause(leaving: int, desk: Desk) -> None:
    """Trois places servent à la lecture d'avance. La passe en demande cinq, la relecture du compte comprise."""
    fill(desk, leaving=leaving)
    desk.ahead(FX)
    assert desk.facts.kept(FX) is not None
    with capture_logs() as logs:
        assert desk.facts.prepare(FX) is Prepared.QUOTA_BUSY
    assert desk.watch.worst() is None and desk.held
    assert not [log for log in logs if log["log_level"] in ("error", "critical")]
    desk.wait(60)
    desk.quote_all()
    desk.ahead(FX)  # les faits d'avant ont vieilli : ils se relisent, sans pénalité
    assert desk.facts.prepare(FX) is READY


def test_a_quota_busy_once_is_not_busy_for_ever(desk: Desk) -> None:
    desk.ahead(FX)
    with pytest.MonkeyPatch.context() as only_once:
        breaks(only_once, desk, "positions", QuotaBusyError("quota"))
        assert desk.facts.prepare(FX) is Prepared.QUOTA_BUSY
    assert desk.facts.prepare(FX) is READY


def test_a_reading_ahead_refused_by_the_quota_is_made_again_at_the_next_pass(desk: Desk) -> None:
    fill(desk, leaving=0)
    desk.wait(13)
    assert desk.facts.prepare(FX) is Prepared.QUOTA_BUSY and desk.facts.kept(FX) is None
    desk.wait(13)  # la minute libère des places ; après un vrai échec, il faudrait attendre 15 secondes
    desk.ahead(FX)
    assert desk.facts.kept(FX) is not None


@pytest.mark.parametrize("name", ["symbol_info", "last_tick", "calc_margin"])
def test_a_reading_ahead_cut_by_the_terminal_is_made_again_at_the_next_pass(name: str, desk: Desk) -> None:
    """La session garde ici son numéro : rien d'autre n'oublie la lecture commencée. Le passage suivant ne lit que ce
    symbole ; il ne juge pas sur un fait manquant."""
    with pytest.MonkeyPatch.context() as only_once:
        breaks(only_once, desk, name, BrokerDisconnectedError("perdu"))
        desk.ahead(FX)
    assert isinstance(desk.watch.worst(), TerminalLostError) and desk.facts.kept(FX) is None
    desk.watch.begin()
    desk.wait(2)
    desk.ahead(FX)
    assert desk.facts.kept(FX) is not None and desk.watch.worst() is None
    assert desk.facts.prepare(FX) is READY


def test_a_reading_ahead_cut_by_the_base_is_made_again_at_the_next_pass(desk: Desk) -> None:
    """Le quota vit en base : perdue, elle coupe la lecture sans que le terminal y soit pour rien."""
    with pytest.MonkeyPatch.context() as only_once:
        breaks(only_once, desk, "symbol_info", BaseLostError("quota"))
        with pytest.raises(BaseLostError):
            desk.facts.prepare(FX)
    desk.watch.begin()
    desk.wait(2)
    desk.ahead(FX)
    assert desk.facts.kept(FX) is not None and desk.facts.prepare(FX) is READY


def test_a_quota_that_fills_after_the_reading_takes_nothing_away(desk: Desk) -> None:
    desk.ahead(FX)
    assert desk.facts.prepare(FX) is READY
    fill(desk, leaving=0, taken=JUDGED)
    assert complete(desk.facts.broker_facts(SESSION, FX, frozenset()), FX)


def test_when_nothing_is_ready_the_judge_gets_no_fact_at_all(desk: Desk) -> None:
    """L'intention a trop attendu : elle est réclamée quand même. Ni les faits d'avant, ni une partie de ceux-ci."""
    desk.ahead(FX)
    assert desk.facts.prepare(FX) is READY  # puis la file n'a pas répondu
    fill(desk, leaving=0, taken=JUDGED)
    assert desk.facts.prepare(FX) is Prepared.QUOTA_BUSY
    with pytest.raises(FactsNotReadyError):
        desk.facts.broker_facts(SESSION, FX, frozenset())


def fill(desk: Desk, *, leaving: int, taken: int = 0) -> None:
    """Les autres lectures ont pris le quota de la minute, sauf ``leaving`` places. Cela dure environ 35 secondes.
    ``taken`` : celles que l'essai a déjà prises. Oubliées, elles feraient attendre la minute suivante."""
    for _ in range(ORDINARY - taken - leaving):
        desk.adapter._limiter.acquire(INFO)


# --- les faits lus d'avance -------------------------------------------------------------------------------------------


def test_one_symbol_is_read_at_each_pass(desk: Desk) -> None:
    desk.held_symbols = frozenset({FX, GOLD, THIRD})
    for _ in range(3):
        before = len(desk.sim.calls)
        assert desk.facts.prepare(FX) is READING
        assert desk.sim.calls[before:] == ["symbol_info_tick", "symbol_info", "order_calc_margin", "order_calc_margin"]
    assert all(desk.facts.kept(name) for name in (FX, GOLD, THIRD))


def test_a_fact_read_ahead_keeps_its_true_hour(desk: Desk) -> None:
    desk.ahead(FX)
    desk.wait(20)
    desk.quote_all()
    assert desk.facts.prepare(FX) is READY
    facts = desk.facts.broker_facts(SESSION, FX, frozenset())
    assert facts.symbols is not None and facts.account is not None
    one, then = facts.symbols[FX], START + timedelta(seconds=60)
    assert one.spec is not None and one.margins is not None and one.tick is not None
    assert {one.spec.captured_at, *(margin.measured_at for margin in one.margins.values())} == {then}
    assert one.tick.time_utc == facts.account.captured_at == then + timedelta(seconds=20)


def test_the_hour_of_a_fact_is_taken_before_its_first_reading(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    def slow(symbol: str) -> BrokerSymbolInfo:
        desk.wait(5)
        return desk.adapter.symbol_info(symbol)

    monkeypatch.setattr(desk.reads, "_symbol_info", slow)
    begun = desk.wall.now()
    desk.ahead(FX)
    kept = desk.facts.kept(FX)
    assert kept is not None and kept.margins is not None and kept.at == begun
    assert {margin.measured_at for margin in kept.margins.values()} == {begun}


def test_a_fact_too_old_is_read_again_before_anything_is_judged(desk: Desk) -> None:
    desk.ahead(FX)
    desk.wait(LIMIT.total_seconds() + 0.1)
    desk.quote_all()
    assert desk.facts.kept(FX) is None
    desk.ahead(FX)
    kept = desk.facts.kept(FX)
    assert kept is not None and kept.at == desk.wall.now()


def test_a_pass_that_lasted_leaves_time_to_judge(desk: Desk) -> None:
    desk.ahead(FX)
    desk.wait(22)
    desk.quote_all()
    desk.meanwhile = lambda: desk.wait(3.5)
    assert desk.facts.prepare(FX) is READY


def test_a_pass_that_lasted_too_long_sends_back_to_reading(desk: Desk) -> None:
    """Le quota borne ses attentes, pas la durée des appels : un terminal lent laisserait vieillir un fait."""
    desk.ahead(FX)
    desk.wait(22)
    desk.quote_all()
    desk.meanwhile = lambda: desk.wait(8)
    assert desk.facts.prepare(FX) is READING
    with pytest.raises(FactsNotReadyError):
        desk.facts.broker_facts(SESSION, FX, frozenset())
    desk.meanwhile = lambda: None
    desk.ahead(FX)
    assert desk.facts.prepare(FX) is READY


@pytest.mark.parametrize("name", AHEAD)
def test_a_failed_reading_ahead_leaves_neither_the_new_nor_the_old(name: str, desk: Desk) -> None:
    desk.ahead(FX)
    desk.wait(27)
    assert desk.facts.kept(FX) is not None
    desk.sim.fail_next(name, FAILED)
    desk.ahead(FX)
    assert desk.facts.kept(FX) is None and desk.held and desk.watch.worst() is None
    assert desk.facts.prepare(FX) is READY  # il manque pour de bon : le juge le dira
    facts = desk.facts.broker_facts(SESSION, FX, frozenset())
    assert facts.symbols is not None and facts.symbols[FX].margins is None


def test_a_symbol_found_during_the_pass_is_read_before_the_intent_is_taken(desk: Desk) -> None:
    """Une position ouverte à la main sur un autre symbole, que la boucle n'a pas encore vue."""
    desk.ahead(FX)
    desk.fake.inject_position(GOLD, Side.BUY, Decimal("0.01"))
    assert desk.facts.prepare(FX) is READING and desk.facts.kept(GOLD) is None
    desk.held_symbols = frozenset({FX, GOLD})  # la boucle l'a vue à son tour
    desk.ahead(FX)
    assert desk.facts.kept(GOLD) is not None and desk.facts.prepare(FX) is READY
    assert complete(desk.facts.broker_facts(SESSION, FX, frozenset()), FX, GOLD)


def test_a_symbol_never_priced_is_read_one_pass_later() -> None:
    """La première lecture de son prix attend une seconde : la passe qui le découvre n'a plus le temps de finir."""
    desk = Desk(priced=False)
    desk.ahead(FX)
    desk.fake.inject_position(GOLD, Side.BUY, Decimal("0.01"))
    assert desk.facts.prepare(FX) is Prepared.QUOTA_BUSY and desk.facts.kept(GOLD) is None
    assert desk.watch.worst() is None and desk.held
    desk.held_symbols = frozenset({FX, GOLD})
    desk.ahead(FX)
    assert desk.facts.kept(GOLD) is not None and desk.facts.prepare(FX) is READY
    assert complete(desk.facts.broker_facts(SESSION, FX, frozenset()), FX, GOLD)
    assert max(desk.waited) <= BRIEF.total_seconds()


@pytest.mark.parametrize("known", [True, False], ids=["seen by the loop", "found by the pass"])
def test_too_many_symbols_give_no_fact_and_say_so(known: bool, desk: Desk) -> None:
    desk.ahead(FX)
    names = (GOLD, THIRD, *MORE)
    for name in names:
        desk.fake.inject_position(name, Side.BUY, Decimal("0.01"))
    if known:
        desk.held_symbols = frozenset({FX, *names})
    asked = len(desk.sim.calls)
    with capture_logs() as logs:
        assert desk.facts.prepare(FX) is Prepared.TOO_MANY_SYMBOLS  # jamais une attente sans fin
    with pytest.raises(FactsNotReadyError):
        desk.facts.broker_facts(SESSION, FX, frozenset())
    [told] = [log for log in logs if log["event"] == "xm_facts.too_many_symbols"]
    assert (told["log_level"], told["symbols"]) == ("error", 6)
    assert (len(desk.sim.calls) == asked) == known  # rien ne se lit pour rien


def test_symbols_gone_since_no_longer_hold_the_intent(desk: Desk) -> None:
    desk.held_symbols = frozenset({FX, GOLD, THIRD, *MORE})
    assert desk.facts.prepare(FX) is Prepared.TOO_MANY_SYMBOLS
    desk.held_symbols = frozenset({FX})
    desk.ahead(FX)
    assert desk.facts.prepare(FX) is READY


def test_a_failure_on_another_symbol_leaves_the_facts_of_the_one_judged(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """L'heure du serveur vient alors du seul prix lu : la photographie du compte ne manque pas."""
    desk.fake.inject_position(GOLD, Side.BUY, Decimal("0.01"))
    desk.held_symbols = frozenset({FX, GOLD})
    desk.ahead(FX, FX)
    desk.wait(2)

    def gold_has_none(symbol: str) -> BrokerTick:
        if symbol == GOLD:
            raise BrokerSymbolError("aucun prix")
        return desk.adapter.last_tick(symbol)

    monkeypatch.setattr(desk.reads, "_last_tick", gold_has_none)
    assert desk.facts.prepare(FX) is READY
    facts = desk.facts.broker_facts(SESSION, FX, frozenset())
    assert complete(facts, FX) and facts.symbols is not None and facts.symbols[GOLD].tick is None


# --- les prix ---------------------------------------------------------------------------------------------------------


def test_the_price_the_loop_has_just_read_is_not_asked_again(desk: Desk) -> None:
    """Dans une session déjà connue : son premier regard oublie tout prix lu avant lui."""
    desk.ahead(FX)
    desk.wait(27)
    desk.sim.calls.clear()
    desk.prices.last_tick(FX)
    desk.ahead(FX)
    assert desk.sim.calls.count("symbol_info_tick") == 1 and desk.facts.kept(FX) is not None


def test_an_older_price_is_asked_again(desk: Desk) -> None:
    desk.ahead(FX)
    asked = desk.sim.calls.count("symbol_info_tick")
    desk.wait(1)
    assert desk.facts.prepare(FX) is READY and desk.sim.calls.count("symbol_info_tick") == asked + 1


def test_a_paused_symbol_is_not_asked_during_its_pause(desk: Desk) -> None:
    desk.sim.fail_next("symbol_info_tick", FAILED)
    desk.ahead(FX)
    assert desk.prices.paused(FX)
    asked = desk.sim.calls.count("symbol_info_tick")
    for _ in range(20):
        desk.wait(2)
        desk.facts.prepare(FX)
    assert desk.sim.calls.count("symbol_info_tick") == asked


@pytest.mark.parametrize("name", ["history_deals_get", "symbol_info", "order_calc_margin"])
def test_a_failure_elsewhere_never_pauses_a_price(name: str, desk: Desk) -> None:
    """Le bloc arrêté répond la même erreur sans appeler le terminal : elle passerait pour un prix qui le fait tomber.
    Deux symboles en pause arrêtent tous les prix pour dix minutes."""
    desk.fake.inject_position(GOLD, Side.BUY, Decimal("0.01"))
    desk.held_symbols = frozenset({FX, GOLD})
    desk.ahead(FX, FX)
    desk.wait(27 if name in AHEAD else 2)
    desk.sim.calls.clear()
    desk.sim.fail_next(name, FAILED)
    desk.facts.prepare(FX)
    assert name in desk.sim.calls and not desk.prices.paused(FX) and not desk.prices.paused(GOLD)


# --- un fait manquant -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", FOR_AN_ENTRY)
def test_a_failed_read_for_the_entry_is_a_missing_fact_and_the_session_stays(name: str, desk: Desk) -> None:
    desk.sim.fail_next(name, FAILED)
    facts = desk.read()
    assert not complete(facts, FX) and (facts.deals is None) == (name == "history_deals_get")
    assert desk.held and desk.watch.worst() is None
    [failed] = [held for held in desk.for_entry if held and held[-1] == name][:1]
    assert failed.index(name) == len(failed) - 1  # rien d'autre ne se demande au terminal
    assert desk.sim.calls[-1] == "account_info"


@pytest.mark.parametrize("name", FOR_AN_ENTRY)
def test_a_due_close_leaves_after_the_failed_read(name: str, desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    bench = Bench()
    known = bench.broker.positions

    def by_the_terminal(**filters: Any) -> Any:
        desk.adapter.positions()
        return known(**filters)

    monkeypatch.setattr(bench.broker, "positions", by_the_terminal)
    desk.sim.fail_next(name, FAILED)
    desk.read()
    assert bench.act() is True
    assert bench.sent == [bench.issuer.command] and desk.held


# --- ce qui juge le terminal ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", JUDGES)
def test_a_lost_terminal_gives_no_fact_and_is_noted(name: str, desk: Desk) -> None:
    desk.ahead(FX)
    desk.sim.fail_next(name, FAILED)
    with pytest.raises(BrokerError):
        desk.facts.prepare(FX)
    assert not desk.adapter.session_open and isinstance(desk.watch.worst(), TerminalLostError)


def test_a_session_renewed_during_the_pass_gives_no_fact(desk: Desk) -> None:
    desk.ahead(FX)
    desk.meanwhile = lambda: setattr(desk, "renewals", 1)
    with pytest.raises(AttestationError):
        desk.facts.prepare(FX)
    assert desk.adapter.session_open and isinstance(desk.watch.worst(), TerminalLostError)


def test_a_session_renewed_since_forgets_what_was_read_ahead(desk: Desk) -> None:
    desk.ahead(FX)
    desk.wait(2)
    desk.prices.last_tick(FX)
    desk.renewals += 1
    assert desk.facts.kept(FX) is None
    asked = desk.sim.calls.count("symbol_info_tick")
    desk.ahead(FX)
    assert desk.facts.kept(FX) is not None and desk.sim.calls.count("symbol_info_tick") == asked + 1


def test_a_session_renewed_after_the_reading_gives_the_judge_nothing_of_it(desk: Desk) -> None:
    desk.ahead(FX)
    assert desk.facts.prepare(FX) is READY
    desk.renewals += 1
    asked = len(desk.sim.calls)
    with pytest.raises(AttestationError):
        desk.facts.broker_facts(SESSION, FX, frozenset())
    assert len(desk.sim.calls) == asked and isinstance(desk.watch.worst(), TerminalLostError)


def test_a_session_already_lost_asks_nothing(desk: Desk) -> None:
    desk.adapter.disconnect()
    desk.sim.calls.clear()
    with pytest.raises(AttestationError):
        desk.facts.prepare(FX)
    assert desk.sim.calls == [] and desk.brief == [] and isinstance(desk.watch.worst(), TerminalLostError)


def test_another_account_seen_at_the_end_gives_no_fact_then_nor_later(desk: Desk) -> None:
    def changed() -> None:
        desk.sim.account_override["login"] = ACCOUNT.login + 1

    desk.ahead(FX)
    desk.meanwhile = changed
    with pytest.raises(AccountChangedError):
        desk.facts.prepare(FX)
    assert isinstance(desk.watch.worst(), TerminalLostError)
    desk.sim.account_override.clear()
    desk.meanwhile = lambda: None
    asked = len(desk.sim.calls)
    with pytest.raises(BrokerError):
        desk.facts.prepare(FX)
    assert len(desk.sim.calls) == asked


# --- aucune lecture n'échappe à la garde ------------------------------------------------------------------------------


def breaks(monkeypatch: pytest.MonkeyPatch, desk: Desk, name: str, error: Exception) -> None:
    def broken(*_args: object, **_kwargs: object) -> NoReturn:
        raise error

    monkeypatch.setattr(desk.reads, f"_{name}", broken)


def test_the_reads_named_here_are_all_those_of_the_pass() -> None:
    named = {name for name, one in vars(FactsSource).items() if inspect.isfunction(one) and not name.startswith("_")}
    assert named == set(READS)


@pytest.mark.parametrize("name", READS)
def test_a_terminal_lost_by_any_read_is_noted(name: str, desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    breaks(monkeypatch, desk, name, BrokerDisconnectedError("perdu"))
    with suppress(BrokerError):
        desk.read()
    assert isinstance(desk.watch.worst(), TerminalLostError)


@pytest.mark.parametrize("name", READS)
def test_a_base_lost_by_the_quota_of_any_read_is_noted(name: str, desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    breaks(monkeypatch, desk, name, BaseLostError("quota"))
    with pytest.raises(BaseLostError):
        desk.read()
    assert isinstance(desk.watch.worst(), BaseLostError)
    with desk.adapter.entry_reads(), desk.time.patience.brief():  # les blocs se sont refermés
        pass


@pytest.mark.parametrize("name", READS)
def test_a_quota_refused_to_any_read_is_never_a_missing_fact(
    name: str, desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk.ahead(FX)
    desk.wait(27)
    desk.quote_all()
    breaks(monkeypatch, desk, name, QuotaBusyError("quota"))
    answers = {desk.facts.prepare(FX), desk.facts.prepare(FX)}
    assert Prepared.QUOTA_BUSY in answers and READY not in answers
    assert desk.watch.worst() is None


def base_lost_behind(message: str) -> ValueError:
    """Comme ``CommandNames`` : la panne de la base change de nom, et reste sa cause."""
    error = ValueError(message)
    error.__cause__ = lost()
    return error


GIVEN = ["resolve_command", "server_clock", "other_accounts"]
"""Les fonctions reçues : elles lisent hors du compte, souvent dans la base."""


def given_breaks(desk: Desk, name: str, error: Exception) -> None:
    def broken(*_args: object) -> NoReturn:
        raise error

    if name == "resolve_command":  # ne se demande que pour une transaction d'un programme
        desk.fake.inject_position(FX, Side.BUY, Decimal("0.01"), comment=COMMENT, reason=DealReasonRaw.EXPERT)
        desk.resolve = broken
    elif name == "server_clock":
        desk.meanwhile = broken
    else:
        desk.others = broken


@pytest.mark.parametrize("name", GIVEN)
def test_a_base_lost_behind_a_given_function_is_noted(name: str, desk: Desk) -> None:
    given_breaks(desk, name, base_lost_behind("illisible"))
    facts = desk.read(others=frozenset({"sim-s02"}))
    missing = dict(zip(GIVEN, (facts.deals, facts.server_clock, facts.other_accounts), strict=True))
    assert missing[name] is None  # sans la garde, il ne resterait que ce fait manquant
    assert isinstance(desk.watch.worst(), BaseLostError)


@pytest.mark.parametrize("name", GIVEN)
def test_a_terminal_lost_behind_a_given_function_is_noted(name: str, desk: Desk) -> None:
    given_breaks(desk, name, BrokerDisconnectedError("perdu"))
    desk.read(others=frozenset({"sim-s02"}))
    assert isinstance(desk.watch.worst(), TerminalLostError)


@pytest.mark.parametrize("name", GIVEN)
def test_a_given_function_that_only_fails_interrupts_nothing(name: str, desk: Desk) -> None:
    given_breaks(desk, name, ValueError("illisible"))
    desk.read(others=frozenset({"sim-s02"}))
    assert desk.watch.worst() is None


def test_the_facts_of_another_account_are_refused_without_a_read(desk: Desk) -> None:
    desk.ahead(FX)
    assert desk.facts.prepare(FX) is READY
    asked = len(desk.sim.calls)
    with pytest.raises(FactsNotReadyError):
        desk.facts.broker_facts("sim-s02", FX, frozenset())
    assert len(desk.sim.calls) == asked
