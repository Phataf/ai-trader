"""Le service XM assemblé, dont chaque lecture prend sa place dans le vrai limiteur (ADR 0024).

Vrais : la boucle assemblée, le limiteur, la politique du dépôt et le courtier factice. Le courtier factice ne compte
rien : ``Counted`` prend, pour chaque appel, la place que prend le vrai connecteur (``mt5/adapter.py``), et tient sa
réserve des sorties comme lui. Dormir fait avancer l'heure simulée. Résultat ``SIMULATED`` : rien n'est mesuré chez XM.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from decimal import Decimal
from itertools import accumulate
from pathlib import Path
from typing import Any, Final

import pytest
from structlog.testing import capture_logs

from tests.control_path_support import MAGIC
from tests.fake_broker_support import FX, GOLD, fx_symbol, gold_symbol
from tests.mt5_support import policy
from tests.unit import test_xm_assembly as bench
from tests.unit.test_xm_assembly import Service, SessionWorld, unforeseen
from tests.unit.test_xm_connection import FAKE
from traderia.control.exits import ExitDuty
from traderia.core.contracts.enums import RequestCategory, Side
from traderia.core.ids import order_comment, uuid7
from traderia.core.ports import BrokerRequest, BrokerSymbolError, BrokerTradeResult, TradeRetcode
from traderia.mt5.dispatch import Command
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.quota_patience import QuotaPatience
from traderia.mt5.rate_limit import RateLimiter, declares_exit
from traderia.storage.db.signed_entries import SignedEntryRecord

INFO, TRADE = RequestCategory.INFO, RequestCategory.TRADE
READS: Final = {
    "terminal_info": INFO,
    "account_info": INFO,
    "positions": INFO,
    "open_orders": INFO,
    "symbol_info": INFO,
    "last_tick": RequestCategory.PRICE_POLL,
    "history_orders": RequestCategory.HISTORY,
    "history_deals": RequestCategory.HISTORY,
}
MINUTE: Final = 60.0
PAUSE: Final = 3.0  # secondes entre deux passages
LONGEST_WAIT: Final = 2.0  # secondes d'attente du quota, au plus, dans un passage
ALL_PER_MINUTE: Final = 199
ORDINARY_PER_MINUTE: Final = 118
SENDS_PER_MINUTE: Final = 9
STOP: Final = Decimal("1.05000")


@dataclass(frozen=True, slots=True)
class Read:
    at: float
    name: str
    block: str  # "" hors de tout bloc, "due" avant la signature, "signed" pendant l'envoi


class TwoSymbols(SessionWorld):
    """Un second symbole, dont une lecture peut toujours échouer."""

    _gold = False

    def __init__(self, tmp_path: Path) -> None:
        super().__init__(tmp_path)
        rich = replace(FAKE, balance=Decimal(1000))
        self.broker = FakeBroker(clock=self.clock, account=rich, symbols=(fx_symbol(), gold_symbol()))
        self._gold = True
        self.quote()

    def quote(self) -> None:
        super().quote()
        if self._gold:
            self.broker.push_tick(GOLD, Decimal("2000.00"), Decimal("2000.10"))

    def bare(self, symbol: str) -> int:
        """Une position du programme qui a perdu son stop : sa fermeture devient due."""
        command_id = uuid7()
        ticket = self.broker.inject_position(
            symbol, Side.BUY, Decimal("0.01"), magic=MAGIC, comment=order_comment(command_id)
        )
        self.known.append(
            SignedEntryRecord(
                command_id=command_id,
                symbol=symbol,
                side=Side.BUY,
                volume_lots=Decimal("0.01"),
                stop_loss=STOP if symbol == FX else Decimal("1900.00"),
                order_tickets=frozenset({ticket}),
            )
        )
        return ticket


class Counted:
    """Le limiteur du service, et la réserve de ses lectures (``ExitReads``)."""

    def __init__(self, world: SessionWorld, monkeypatch: pytest.MonkeyPatch) -> None:
        self.world = world
        self.start = world.clock.now()
        self.patience = QuotaPatience(self.nap)
        self.limiter = RateLimiter(policy(), monotonic=self.now, sleep=self.patience)
        self.block = ""
        self.counting = False
        self.reads: list[Read] = []
        self.naps: list[float] = []  # du service seul, jamais de l'essai qui prépare ses envois
        self.opened: list[tuple[float, int]] = []  # blocs d'avant la signature, par ticket
        self.missing: set[tuple[str, str]] = set()  # lecture et symbole qui échouent toujours
        self.refused: Counter[int] = Counter()  # refus du courtier encore à donner, par position
        self.closed: dict[int, float] = {}
        self.sends: list[float] = []  # tous les envois du connecteur, refusés compris
        self.at_first_close: Callable[[], None] | None = None  # ce qui arrive pendant le passage qui ferme
        self.full_at: int | None = None  # rang de la lecture réservée devant laquelle le quota est plein, une fois
        for name, category in READS.items():
            monkeypatch.setattr(FakeBroker, name, self.charged(name, category, getattr(FakeBroker, name)))
        monkeypatch.setattr(FakeBroker, "send", self.sending(FakeBroker.send))
        monkeypatch.setattr(bench, "Place", lambda: self.limiter)
        monkeypatch.setattr(bench, "QuotaPatience", lambda _never: self.patience)
        monkeypatch.setattr(bench, "NothingCounted", lambda: self)

    def now(self) -> float:
        return float((self.world.clock.now() - self.start).total_seconds())

    def nap(self, seconds: float) -> None:
        if self.counting:
            self.naps.append(seconds)
        self.world.clock.advance(seconds + 0.001)  # l'horloge factice arrondit à la microseconde
        self.world.quote()

    # --- la réserve, comme l'adaptateur

    @contextmanager
    def _within(self, block: str) -> Iterator[None]:
        if self.block:
            pytest.fail(f"bloc {block} ouvert dans le bloc {self.block}")
        self.block = block
        try:
            yield
        finally:
            self.block = ""

    @contextmanager
    def signed(self, command: Command) -> Iterator[None]:
        if not declares_exit(command):
            yield
            return
        with self._within("signed"):
            yield

    @contextmanager
    def due(self, duty: ExitDuty) -> Iterator[None]:
        self.opened.append((self.now(), duty.position_ticket))
        with self._within("due"):
            yield

    # --- les places

    def reserved(self) -> list[Read]:
        return [one for one in self.reads if one.block]

    def take(self, name: str, category: RequestCategory, symbol: str | None) -> None:
        if not self.counting:
            return
        if category is INFO and self.block and self.full_at == len(self.reserved()):
            self.full_at = None
            self.patience(40.0)  # le budget commun demande d'attendre
        self.limiter.acquire(category, symbol, for_exit=bool(self.block))
        if category is INFO:
            self.reads.append(Read(at=self.now(), name=name, block=self.block))

    def charged(self, name: str, category: RequestCategory, real: Callable[..., Any]) -> Callable[..., Any]:
        def read(broker: FakeBroker, *args: Any, **kwargs: Any) -> Any:
            self.take(name, category, args[0] if category is RequestCategory.PRICE_POLL else None)
            if args and (name, args[0]) in self.missing:
                raise BrokerSymbolError("illisible")
            with self.uncounted():
                return real(broker, *args, **kwargs)

        return read

    def sending(self, real: Callable[[FakeBroker, BrokerRequest], BrokerTradeResult]) -> Callable[..., Any]:
        """Sa place d'envoi, puis la liaison relue, comme ``prepare_send`` pour une fermeture."""

        def send(broker: FakeBroker, request: BrokerRequest) -> BrokerTradeResult:
            ticket = request.position_ticket
            if ticket is None or self.block != "signed":
                pytest.fail("seule une fermeture signée part de ces essais")
            self.take("send", TRADE, None)
            self.sends.append(self.now())
            self.take("terminal_info", INFO, None)
            if self.refused[ticket] > 0:
                self.refused[ticket] -= 1
                return BrokerTradeResult(retcode=int(TradeRetcode.REJECT))
            if ticket in self.closed:
                pytest.fail(f"seconde fermeture de la position {ticket}")
            self.closed[ticket] = self.now()
            with self.uncounted():
                answer = real(broker, request)
                happens, self.at_first_close = self.at_first_close, None
                if happens is not None:
                    happens()
                return answer

        return send

    def ordinary_sends(self, count: int) -> None:
        """Des ordres d'ouverture partis juste avant : ils prennent leur place, comme une fermeture."""
        for _ in range(count):
            self.limiter.acquire(TRADE)
            self.sends.append(self.now())

    @contextmanager
    def uncounted(self) -> Iterator[None]:
        """Le courtier factice s'appelle lui-même : une seule place par demande."""
        before, self.counting = self.counting, False
        try:
            yield
        finally:
            self.counting = before

    # --- le service

    def passes(self, service: Service, seconds: float) -> None:
        """Des passages pendant ce temps simulé, avec les plafonds vérifiés à la fin."""
        end = self.now() + seconds
        while self.now() < end:
            self.world.clock.advance(PAUSE)
            self.world.quote()
            self.counting = True
            try:
                with capture_logs() as logs:
                    service.made.loop.run_once()
                    service.made.pulse.safe_turn(service.signs, self.world.kill_switch)  # sans lui, aucune entrée
            finally:
                self.counting = False
            service.lines += [(service.monotonic(), line) for line in logs]
            if found := unforeseen(logs):
                pytest.fail(f"panne rattrapée par le service : {found}")
        self.never_over()

    def places_left(self) -> int:
        """Envois que la minute permet encore au connecteur."""
        return SENDS_PER_MINUTE - sum(at > self.now() - MINUTE for at in self.sends)

    def never_over(self) -> None:
        assert fullest_minute([one.at for one in self.reads]) <= ALL_PER_MINUTE
        assert fullest_minute([one.at for one in self.reads if not one.block]) <= ORDINARY_PER_MINUTE
        assert fullest_minute(self.sends) <= SENDS_PER_MINUTE

    def slept_too_long(self) -> list[float]:
        return [seconds for seconds in self.naps if seconds > LONGEST_WAIT]


def fullest_minute(taken: list[float]) -> int:
    marks = sorted([(at, 1) for at in taken] + [(at + MINUTE, -1) for at in taken])
    return max(accumulate(step for _, step in marks), default=0)
