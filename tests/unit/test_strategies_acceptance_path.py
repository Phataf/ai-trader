"""Ordres de recette sur le banc de parcours du chantier 1 (parcours C, incrément 2).

Le plan de recette décide sur les barres lues du courtier factice ; chaque intention passe par le jugement, les deux
moteurs, la commande signée, la préparation et l'envoi du banc (``tests/control_path_support``, importé tel quel).
Ordres au marché seulement ; aucune entrée nouvelle tant qu'une position, un reliquat ou une entrée incertaine
subsiste. La taille est celle que le Risk Engine décide : la règle T1 n'est pas encore sur ``main``, et aucun test ne
fixe sa valeur. La recette vise EURUSD seul (« EURUSD d'abord ; or exclu ») : un EURUSD fictif s'ajoute au banc, ici
même. ``EURUSD`` y est le nom générique de l'instrument, pas un nom de symbole XM. Tout est ``SIMULATED`` : aucune
valeur XM, aucune mesure, aucun gain.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from tests.control_path_support import COMMISSION, Path, PathSettings, path_mandate
from tests.factories import strategy
from tests.fake_broker_support import LOGIN, PASSWORD, SERVER, START, account, fx_symbol
from traderia.control.commands import CommandRefusedError
from traderia.control_service.outcomes import Judged
from traderia.core.contracts import (
    Approach,
    AssetClass,
    Bar,
    DataOrigin,
    ManagementCommand,
    OrderCommand,
    OrderType,
    Side,
    StrategyHorizon,
    Tick,
    TradeIntent,
    TradingMode,
    ValidationStatus,
)
from traderia.core.contracts.enums import CommandStatus, ComplianceStatus, RiskDecisionStatus
from traderia.core.contracts.market import Timeframe
from traderia.core.ports import BrokerOrderType, BrokerRequest, TradeAction
from traderia.core.status_journal import VerifiedStatus
from traderia.mt5 import translate
from traderia.mt5.fake_broker import FakeBroker, FakeSymbol, Timeout
from traderia.strategies import (
    ACCEPTANCE_STRATEGY_ID,
    AcceptanceBook,
    AcceptanceBookError,
    AcceptanceOrders,
    AcceptancePlan,
    BookItem,
    IntentContext,
)

pytestmark = pytest.mark.unit

D = Decimal
M1 = timedelta(minutes=1)
VERSION = "1.0.0"
BARS = 60
R = "xm-demo-r"  # terminal R : la recette n'envoie que de là, en démo (règle T1, H-ACCOUNT-R-REF)
SIM = IntentContext(R, TradingMode.DEMO, DataOrigin.SIMULATED)
CHANGE = UUID("0193f0a0-0000-7000-8000-00000000c002")
EURUSD = "EURUSD"
OTHER = "USDTEST"
FIXTURE = "resting-order-fixture"  # source de l'ordre actif posé par un test, hors recette


# --- le livre de la recette : positions, reliquats, entrées incertaines ---------------------------------------------


def position(ticket: int, volume: str = "0.01", *, symbol: str = EURUSD, comment: str = "tia:x") -> BookItem:
    return BookItem(kind="POSITION", symbol=symbol, ticket=ticket, volume_lots=D(volume), comment=comment)


def resting(ticket: int, volume: str = "0.01", *, symbol: str = EURUSD, comment: str = "tia:x") -> BookItem:
    return BookItem(kind="RESTING_ORDER", symbol=symbol, ticket=ticket, volume_lots=D(volume), comment=comment)


def test_an_empty_book_lets_the_plan_enter() -> None:
    book = AcceptanceBook()
    assert not book.has_exposure(EURUSD)
    assert book.exposure(EURUSD) == () and book.volume(EURUSD) == 0


def test_a_position_blocks_its_own_symbol_only() -> None:
    book = AcceptanceBook(items=(position(7),))
    assert book.has_exposure(EURUSD)
    assert not book.has_exposure(OTHER)


def test_a_remainder_still_resting_blocks_the_symbol() -> None:
    book = AcceptanceBook(items=(resting(8, "0.02"),))
    assert book.has_exposure(EURUSD) and book.volume(EURUSD) == D("0.02")
    assert not book.has_exposure(OTHER)


def test_an_entry_without_a_known_outcome_blocks_every_symbol() -> None:
    """Son symbole et son volume sont ceux de la commande, mais l'issue est inconnue : rien n'entre nulle part."""
    book = AcceptanceBook(uncertain=frozenset({CHANGE}))
    assert book.has_exposure(EURUSD) and book.has_exposure(OTHER)


def test_two_items_with_one_comment_and_two_tickets_both_count() -> None:
    """Le commentaire d'ordre ne relie rien : deux tickets sont deux expositions."""
    book = AcceptanceBook(items=(position(7, "0.01", comment="tia:same"), position(9, "0.03", comment="tia:same")))
    assert book.exposure(EURUSD) == book.items
    assert book.volume(EURUSD) == D("0.04")


def test_a_position_and_its_remainder_add_even_with_one_ticket_and_one_comment() -> None:
    """Après une exécution partielle, la position porte le ticket de l'ordre resté actif : volume exécuté et reliquat
    sont deux expositions, additionnées (ADR 0043, addendum 1, erratum 1), jamais leur maximum."""
    book = AcceptanceBook(items=(position(7, "0.01", comment="tia:same"), resting(7, "0.02", comment="tia:same")))
    assert len(book.exposure(EURUSD)) == 2
    assert book.volume(EURUSD) == D("0.03")


@pytest.mark.parametrize(
    ("items", "reason"),
    [
        ((position(7), position(7, "0.02")), "deux fois le même ticket"),
        ((position(0),), "ticket"),
        ((position(7, "0"),), "volume"),
        ((position(7, "-0.01"),), "volume"),
        ((position(7, symbol=""),), "symbole"),
    ],
)
def test_an_ambiguous_book_is_refused(items: tuple[BookItem, ...], reason: str) -> None:
    with pytest.raises(AcceptanceBookError, match=reason):
        AcceptanceBook(items=items)


def test_an_unknown_kind_is_refused() -> None:
    with pytest.raises(AcceptanceBookError, match="nature"):
        AcceptanceBook(items=(BookItem(kind="DEAL", symbol=EURUSD, ticket=1, volume_lots=D(1)),))  # type: ignore[arg-type]


# --- le banc : intentions de recette, jugement, commande signée, envoi ----------------------------------------------


def eurusd() -> FakeSymbol:
    """Paire fictive du banc (5 décimales, 1 point par lot vaut 1 USD), sous le nom EURUSD, avec la commission du
    banc pour que le coût mesuré et le coût débité soient les mêmes."""
    return fx_symbol(name=EURUSD, commission_per_lot=COMMISSION)


class RecettePath(Path):
    """Le banc du chantier 1, tel quel ; s'ajoutent le terminal fictif à EURUSD seul, le statut vérifié et l'horizon
    enregistré des stratégies du test."""

    def __init__(self, settings: PathSettings | None = None) -> None:
        super().__init__(settings)
        # Le banc ne connaît que ses symboles fictifs ; la recette vise EURUSD seul. Même horloge, même compte.
        self.broker = FakeBroker(clock=self.clock, account=account(), symbols=(eurusd(),))
        self.broker.connect(LOGIN, SERVER, PASSWORD)

    def verified_status(
        self, strategy_id: str, version: str, public_keys: Mapping[str, Ed25519PublicKey]
    ) -> VerifiedStatus:
        self.hook("verified_status")
        return VerifiedStatus(
            strategy_id=strategy_id,
            version=version,
            status=ValidationStatus.DEMO_ADMITTED,
            change_id=CHANGE,
            anomalies=(),
        )

    def registered_horizon(self, strategy_id: str, version: str) -> StrategyHorizon:
        self.hook("registered_horizon")
        return StrategyHorizon.SCALP if strategy_id == ACCEPTANCE_STRATEGY_ID else StrategyHorizon.INTRADAY

    def _managing(self, held: Any, **over: Any) -> ManagementCommand:
        # Le banc signe ses commandes de gestion pour le compte par défaut des fabriques (A) ; ici, celui du banc.
        return super()._managing(held, **{"account_ref": self.account_ref, **over})


def recette_path() -> RecettePath:
    allowed = (Approach.ACCEPTANCE_TEST, Approach.DETERMINISTIC)  # la seconde sert seulement à poser un reliquat
    mandate = path_mandate(
        account_refs=(R,),
        allowed_approaches=allowed,
        allowed_asset_classes=(AssetClass.FX_MAJOR,),
        allowed_symbols=(EURUSD,),
    )
    return RecettePath(PathSettings(mandate=mandate, account_ref=R))


def plan() -> AcceptancePlan:
    return AcceptancePlan(
        version=VERSION,
        symbol=EURUSD,
        timeframe="M1",
        start=START + 5 * M1,
        end=START + (BARS - 2) * M1,
        every_bars=3,
        side_rule="ALTERNATE",
        lookback=3,
        stop_ranges=D(2),
        target_ranges=D(2),
    )


@dataclass
class View:
    now: datetime
    series: tuple[Bar, ...]

    @property
    def symbols(self) -> tuple[str, ...]:
        return (EURUSD,)

    def bars(self, symbol: str, timeframe: Timeframe, count: int | None = None) -> tuple[Bar, ...]:
        closed = tuple(b for b in self.series if b.open_time_utc + M1 <= self.now)
        return closed if count is None else closed[-count:]

    def quote(self, symbol: str) -> Tick | None:
        """Les ordres de recette ne lisent aucune cotation : leurs niveaux sont fixés par le plan."""
        return None


def book_of(path: Path) -> AcceptanceBook:
    """Ce que le compte montre au moment de décider : positions, ordres encore actifs, entrées sans issue connue."""
    now = path.clock.now()
    held = tuple(
        BookItem(kind="POSITION", symbol=p.symbol, ticket=p.ticket, volume_lots=p.volume, comment=p.comment)
        for p in path.broker.positions()
    )
    rest = tuple(
        BookItem(
            kind="RESTING_ORDER", symbol=o.symbol, ticket=o.ticket, volume_lots=o.volume_current, comment=o.comment
        )
        for o in path.broker.open_orders()
    )
    unsettled = path.unsettled_entries(path.account_ref, as_of=now)
    return AcceptanceBook(items=held + rest, uncertain=frozenset(unsettled.command_ids))


@dataclass
class Session:
    """Une séance de recette sur le banc : ticks, barres, décisions, jugements, envois."""

    path: RecettePath = field(default_factory=recette_path)
    orders: AcceptanceOrders = field(default_factory=lambda: AcceptanceOrders(plan(), SIM))
    intents: list[TradeIntent] = field(default_factory=list)
    judged: dict[UUID, Judged] = field(default_factory=dict)  # par identifiant d'intention
    signed: list[OrderCommand] = field(default_factory=list)
    refused: list[TradeIntent] = field(default_factory=list)
    blocked: list[datetime] = field(default_factory=list)  # créneaux où le livre a retenu l'entrée
    state: int = 20261216

    def bid(self, price: Decimal) -> Decimal:
        """Marche pseudo-aléatoire en points entiers (0,00001), reproductible."""
        self.state = (1_103_515_245 * self.state + 12_345) % 2**31
        return price + D((self.state >> 16) % 81 - 40).scaleb(-5)

    def tick(self, at: datetime, bid: Decimal) -> None:
        self.path.clock.advance((at - self.path.clock.now()).total_seconds())
        self.path.broker.push_tick(EURUSD, bid, bid + D("0.00010"))

    def bars(self) -> tuple[Bar, ...]:
        broker = self.path.broker
        columns = broker.bars_range(EURUSD, "M1", 0, broker.server_time() + 60)
        return translate.bars(
            columns,
            symbol=EURUSD,
            timeframe="M1",
            source=broker,
            mode=TradingMode.DEMO,
            account_ref=self.path.account_ref,
            normalizer=self.path.normalizer,
        )

    def decide(self) -> None:
        now = self.path.clock.now()
        book = book_of(self.path)
        if self.orders.plan.slot(now) is not None and book.has_exposure(EURUSD):
            self.blocked.append(now)
        for wanted in self.orders.on_bar(View(now, self.bars()), book):
            self.intents.append(wanted)
            judged = self.path.judge(wanted)
            assert isinstance(judged, Judged), judged
            self.judged[wanted.intent_id] = judged
            try:
                command = self.path.sign(wanted, judged)
            except CommandRefusedError:
                self.refused.append(wanted)
                continue
            self.signed.append(command)
            self.path.dispatcher().dispatch(command)

    def run(self, minutes: range = range(1, BARS)) -> Session:
        price = D("1.10000")
        for m in minutes:
            opened = START + m * M1
            price = self.bid(price)
            self.tick(opened, price)  # ouverture de la barre m, clôture de la barre m - 1 : instant de décision
            self.decide()
            for seconds in (20, 40):
                price = self.bid(price)
                self.tick(opened + timedelta(seconds=seconds), price)
        return self


def entries(session: Session) -> list[BrokerRequest]:
    return [r for r in session.path.requests if r.position_ticket is None]


@pytest.fixture(scope="module")
def session() -> Session:
    return Session().run()


def test_the_plan_reaches_the_broker_only_through_both_engines_and_a_signed_command(session: Session) -> None:
    assert session.signed, "la séance doit envoyer au moins une entrée"
    broker = session.path.broker
    assert broker.send_count == len(session.signed) == len(session.path.requests)
    made = {i.intent_id for i in session.intents}
    for command in session.signed:
        assert command.intent_id in made
        judged = session.judged[command.intent_id]
        assert (command.risk_decision_id, command.compliance_decision_id) == (
            judged.risk.decision_id,
            judged.compliance.decision_id,
        )
        assert session.path.journal.status(command.command_id) in {CommandStatus.FILLED, CommandStatus.SENT}


def test_what_either_engine_refuses_is_never_signed_nor_sent(session: Session) -> None:
    """Le plan ne se retient pas lui-même après des pertes : ce sont les moteurs qui refusent, et rien ne part."""
    assert session.refused, "la séance doit montrer au moins un refus des moteurs"
    for wanted in session.refused:
        judged = session.judged[wanted.intent_id]
        assert (
            RiskDecisionStatus.REJECTED is judged.risk.status or ComplianceStatus.REJECTED is judged.compliance.status
        )
    assert not {c.intent_id for c in session.signed} & {i.intent_id for i in session.refused}
    assert len(session.signed) + len(session.refused) == len(session.intents)


def test_only_market_deals_are_sent_and_no_order_is_left_resting(session: Session) -> None:
    sent = session.path.requests
    assert sent and sent == entries(session)
    assert {r.action for r in sent} == {TradeAction.DEAL}
    assert {r.order_type for r in sent} <= {BrokerOrderType.BUY, BrokerOrderType.SELL}
    assert all(i.order_type is OrderType.MARKET for i in session.intents)
    assert session.path.broker.open_orders() == ()


def test_the_volume_sent_is_the_one_the_risk_engine_decided(session: Session) -> None:
    """La règle T1 fixe cette valeur (test_strategies_acceptance_t1) ; ce test ne dit que d'où elle vient."""
    for command, request in zip(session.signed, session.path.requests, strict=True):
        assert request.volume == command.volume_lots == session.judged[command.intent_id].risk.volume_lots


def test_each_entry_carries_the_planned_server_stop_and_no_stop_is_ever_moved(session: Session) -> None:
    by_id = {i.intent_id: i for i in session.intents}
    for command, request in zip(session.signed, session.path.requests, strict=True):
        wanted = by_id[command.intent_id]
        assert request.stop_loss == command.stop_loss == wanted.stop_loss
        assert request.take_profit == wanted.take_profit
    assert {r.action for r in session.path.requests} == {TradeAction.DEAL}  # aucun SLTP


def test_no_new_entry_while_a_position_is_open(session: Session) -> None:
    """Le livre retient des créneaux ; jamais deux positions de recette à la fois."""
    assert session.blocked, "la séance doit montrer au moins un créneau retenu par une position"
    blocked = set(session.blocked)
    assert all(i.created_at not in blocked for i in session.intents)
    sides = [i.side for i in session.intents]
    assert set(sides) <= {Side.BUY, Side.SELL}


def test_an_entry_without_an_answer_stops_every_later_entry() -> None:
    """La demande part, le serveur répond hors délai sans rien exécuter : issue inconnue, et plus rien n'entre."""
    session = Session()
    session.path.broker.script_send(Timeout(executed=False))
    session.run()
    (first,) = session.signed
    assert session.path.journal.status(first.command_id) is CommandStatus.UNKNOWN
    assert session.path.broker.positions() == ()
    assert session.path.broker.send_count == 1
    assert len(session.intents) == 1
    assert session.blocked, "les créneaux suivants doivent être retenus par l'entrée incertaine"


def test_a_resting_order_holds_every_slot_until_it_is_cancelled() -> None:
    """Un ordre encore actif sur le symbole (ce qu'est un reliquat pour le livre) retient chaque créneau."""
    session = Session()
    session.tick(START + M1 - timedelta(seconds=30), D("1.10000"))
    resting_order = session.path.enter(
        symbol=EURUSD,
        source=strategy(strategy_id=FIXTURE),
        order_type=OrderType.LIMIT,
        entry_price=D("1.09000"),
        stop_loss=D("1.08900"),
        take_profit=D("1.09500"),
        pending_expires_at=START + timedelta(hours=8),
    )
    session.run(range(1, BARS // 2))
    assert session.intents == [] and session.signed == []
    assert session.blocked
    assert session.path.broker.send_count == 1  # le seul ordre posé
    (order,) = session.path.broker.open_orders()
    assert order.comment == resting_order.comment

    session.path.dispatcher().dispatch(session.path.cancelling(order))
    assert session.path.broker.open_orders() == ()
    session.run(range(BARS // 2, BARS))
    assert session.intents, "le plan reprend une fois l'ordre retiré"


def test_two_sessions_send_the_same_requests() -> None:
    def shape(s: Session) -> list[tuple[Any, ...]]:
        return [(r.order_type, r.volume, r.stop_loss, r.take_profit, r.price) for r in s.path.requests]

    first, second = Session().run(), Session().run()
    assert shape(first) and shape(first) == shape(second)
    assert [i.intent_id for i in first.intents] == [i.intent_id for i in second.intents]


def test_the_session_trades_eurusd_only(session: Session) -> None:
    assert session.path.broker.symbol_names() == (EURUSD,)
    assert {i.symbol for i in session.intents} == {EURUSD}
    assert {r.symbol for r in session.path.requests} == {EURUSD}
    assert session.path.settings.mandate.allowed_symbols == (EURUSD,)


def test_everything_in_the_session_is_simulated(session: Session) -> None:
    assert session.path.broker.data_origin is DataOrigin.SIMULATED
    assert {i.data_origin for i in session.intents} == {DataOrigin.SIMULATED}
    assert {i.source.approach for i in session.intents} == {Approach.ACCEPTANCE_TEST}
    assert {b.data_origin for b in session.bars()} == {DataOrigin.SIMULATED}
