"""Ordres de recette technique (protocole 1.11, porte 1 ; parcours C) : un plan fixé d'avance, jamais une stratégie.

Ce n'est pas une candidate à l'autonomie. Le plan ne cherche aucun avantage, n'est jamais présenté comme rentable et ne
qualifie rien :

- **approche ``ACCEPTANCE_TEST``** : les contrats la refusent en réel (``TradeIntent``, mandat), dans la bibliothèque
  (``StrategySpec``) et dans les campagnes ; elle n'entre dans aucune statistique ni porte statistique (ADR 0009) ;
- **hors de ``STRATEGIES``** : ``build_strategy`` ne la construit jamais ;
- **tout est fixé d'avance** : symbole, unité, cadence, fenêtre, règle de sens, stop et objectif. Les instants et les
  sens se déduisent de l'horloge des barres seule, jamais du sens du prix ni d'un résultat : aucun signal, aucune
  martingale ;
- **sans état** : mêmes barres et même plan donnent les mêmes intentions, aux mêmes identifiants ; un appel tardif ne
  rejoue jamais un créneau ;
- **garde-fous de la composition** : stop serveur et objectif sur chaque intention ; aucune taille (le Risk Engine
  décide ; la taille minimale relève du mandat de recette) ; aucune provenance forgée ; aucun contexte en mode réel ;
- **ordres au marché seulement, un à la fois** : aucune entrée tant qu'une position ou un reliquat subsiste sur le
  symbole, ni tant qu'une entrée signée du compte reste sans issue connue (``AcceptanceBook``, qui relie chaque élément
  par sa nature, son ticket et son volume, jamais par le commentaire d'ordre).

Usage : éprouver la chaîne en simulation (entrée, stop serveur, fermeture par le stop ou l'objectif, verrous, débits,
taille minimale), puis, seulement sur accord du propriétaire, en démo sur le terminal de recette.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Final, Literal, get_args
from uuid import UUID

from traderia.core.contracts import (
    Approach,
    Bar,
    OrderType,
    Side,
    StrategyHorizon,
    StrategyRef,
    TradeIntent,
    ValidationStatus,
)
from traderia.core.contracts.market import Timeframe
from traderia.core.ports import TIMEFRAME_SECONDS
from traderia.core.signing import canonical_json

from .components import average_range, price_quantum
from .composition import DECIMAL_CONTEXT, ExposureReader, IntentContext, MarketReader, check_origin, source_sha256

ACCEPTANCE_STRATEGY_ID: Final = "technical-acceptance"
ACCEPTANCE_TIMEFRAMES: Final[tuple[Timeframe, ...]] = ("M1", "M5", "M15", "H1")
ACCEPTANCE_NAMESPACE: Final = uuid.UUID("1102f47a-7005-4313-af40-fe380eedae9e")
"""Espace des identifiants d'intention de recette, distinct de celui des stratégies de la bibliothèque."""
EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)

SideRule = Literal["ALTERNATE", "BUY", "SELL"]
BookKind = Literal["POSITION", "RESTING_ORDER"]


class AcceptancePlanError(ValueError):
    """Plan refusé, avec toutes ses raisons."""

    def __init__(self, refusals: Sequence[str]) -> None:
        self.refusals = tuple(refusals)
        super().__init__(" ; ".join(self.refusals))


def _positive(value: object) -> bool:
    return isinstance(value, Decimal) and value.is_finite() and value > 0


def _utc(moment: object) -> bool:
    return isinstance(moment, datetime) and moment.utcoffset() == timedelta(0)


@dataclass(frozen=True, slots=True)
class AcceptancePlan:
    """Plan de recette : un créneau toutes les ``every_bars`` barres de ``timeframe``, comptées depuis l'époque Unix,
    dont la clôture tombe dans ``[start, end)``. Le créneau ``n`` est le numéro de sa barre de décision divisé par la
    cadence ; ``ALTERNATE`` achète aux créneaux pairs et vend aux impairs. Stop et objectif sont des multiples de
    l'amplitude moyenne des ``lookback`` barres qui précèdent la barre de décision."""

    version: str
    symbol: str
    timeframe: Timeframe
    start: datetime
    end: datetime
    every_bars: int = 1
    side_rule: SideRule = "ALTERNATE"
    lookback: int = 10
    stop_ranges: Decimal = Decimal(1)
    target_ranges: Decimal = Decimal(1)

    def __post_init__(self) -> None:
        refusals: list[str] = []
        parts = self.version.split(".") if isinstance(self.version, str) else []
        if len(parts) != 3 or not all(p.isdigit() and p.isascii() for p in parts):
            refusals.append("version au format 1.2.3")
        if not isinstance(self.symbol, str) or not self.symbol:
            refusals.append("symbole absent")
        if self.timeframe not in ACCEPTANCE_TIMEFRAMES:
            refusals.append(f"unité hors de {', '.join(ACCEPTANCE_TIMEFRAMES)}")
        if not (_utc(self.start) and _utc(self.end)):
            refusals.append("début et fin en UTC, à fuseau explicite")
        elif not self.start < self.end:
            refusals.append("fenêtre vide : le début doit précéder la fin")
        if isinstance(self.every_bars, bool) or not isinstance(self.every_bars, int) or self.every_bars < 1:
            refusals.append("cadence d'au moins une barre")
        if self.side_rule not in get_args(SideRule):
            refusals.append(f"règle de sens hors de {', '.join(get_args(SideRule))}")
        if isinstance(self.lookback, bool) or not isinstance(self.lookback, int) or self.lookback < 2:
            refusals.append("amplitude moyenne sur au moins deux barres")
        if not _positive(self.stop_ranges):
            refusals.append("stop en amplitudes : décimal fini et positif")
        if not _positive(self.target_ranges):
            refusals.append("objectif en amplitudes : décimal fini et positif")
        if refusals:
            raise AcceptancePlanError(refusals)

    @property
    def step(self) -> timedelta:
        return timedelta(seconds=TIMEFRAME_SECONDS[self.timeframe])

    def parameters(self) -> dict[str, str | int]:
        """Forme canonique du plan : deux écritures d'un même nombre (2 et 2,0) donnent le même plan."""
        return {
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "start": self.start.astimezone(UTC).isoformat(),
            "end": self.end.astimezone(UTC).isoformat(),
            "every_bars": self.every_bars,
            "side_rule": self.side_rule,
            "lookback": self.lookback,
            "stop_ranges": format(self.stop_ranges.normalize(), "f"),
            "target_ranges": format(self.target_ranges.normalize(), "f"),
        }

    def slot(self, close: datetime) -> int | None:
        """Numéro du créneau décidé à ``close``, la clôture d'une barre ; rien hors du plan."""
        if not (_utc(close) and self.start <= close < self.end):
            return None
        elapsed, rest = divmod(close - EPOCH, self.step)
        if rest:
            return None
        ordinal = elapsed - 1  # barre de décision : celle qui se clôt à ``close``
        return None if ordinal % self.every_bars else ordinal // self.every_bars

    def side(self, slot: int) -> Side:
        if self.side_rule == "BUY":
            return Side.BUY
        if self.side_rule == "SELL":
            return Side.SELL
        return Side.BUY if slot % 2 == 0 else Side.SELL


class AcceptanceBookError(ValueError):
    """Livre ambigu, avec toutes ses raisons : la recette n'entre pas sur un livre qu'elle ne sait pas lire."""

    def __init__(self, refusals: Sequence[str]) -> None:
        self.refusals = tuple(refusals)
        super().__init__(" ; ".join(self.refusals))


@dataclass(frozen=True, slots=True, kw_only=True)
class BookItem:
    """Une exposition lue sur le compte : une position, ou un ordre encore actif (un reliquat après une exécution
    partielle). Le commentaire n'est qu'une étiquette : il ne relie ni ne confond jamais deux éléments."""

    kind: BookKind
    symbol: str
    ticket: int
    volume_lots: Decimal
    comment: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class AcceptanceBook:
    """Livre vu par la recette (porte 1, première recette : ordres au marché seulement).

    Une entrée nouvelle attend qu'aucune position ni aucun reliquat ne subsiste sur le symbole, et qu'aucune entrée
    signée du compte ne reste sans issue connue. Les éléments se distinguent par leur nature et leur ticket, et leurs
    volumes s'additionnent : une position et son reliquat sont deux expositions, jamais leur maximum (ADR 0043,
    addendum 1, erratum 1). Une entrée incertaine retient tous les symboles : son issue peut être n'importe laquelle."""

    items: tuple[BookItem, ...] = ()
    uncertain: frozenset[UUID] = frozenset()  # commandes d'entrée signées sans issue connue

    def __post_init__(self) -> None:
        refusals: list[str] = []
        seen: set[tuple[str, int]] = set()
        for item in self.items:
            if item.kind not in get_args(BookKind):
                refusals.append(f"nature {item.kind!r} hors de {', '.join(get_args(BookKind))}")
            if not isinstance(item.symbol, str) or not item.symbol:
                refusals.append("symbole absent")
            if isinstance(item.ticket, bool) or not isinstance(item.ticket, int) or item.ticket < 1:
                refusals.append(f"ticket {item.ticket!r} : entier positif attendu")
            if not _positive(item.volume_lots):
                refusals.append(f"volume du ticket {item.ticket!r} : décimal fini et positif attendu")
            key = (item.kind, item.ticket)
            if key in seen:
                refusals.append(f"deux fois le même ticket {item.ticket!r} ({item.kind})")
            seen.add(key)
        if not all(isinstance(c, UUID) for c in self.uncertain):
            refusals.append("entrée incertaine sans identifiant de commande")
        if refusals:
            raise AcceptanceBookError(refusals)

    def exposure(self, symbol: str) -> tuple[BookItem, ...]:
        return tuple(i for i in self.items if i.symbol == symbol)

    def volume(self, symbol: str) -> Decimal:
        """Positions et reliquats du symbole, additionnés."""
        return sum((i.volume_lots for i in self.exposure(symbol)), Decimal(0))

    def has_exposure(self, symbol: str) -> bool:
        return bool(self.uncertain) or bool(self.exposure(symbol))


_PACKAGE: Final = Path(__file__).resolve().parent


class AcceptanceOrders:
    """Intentions du plan, une au plus par créneau. Satisfait l'interface des stratégies du moteur de backtest et du
    banc de parcours : le même objet sert partout."""

    def __init__(self, plan: AcceptancePlan, context: IntentContext) -> None:
        self.plan = plan
        self.context = context
        self._ref = StrategyRef(
            approach=Approach.ACCEPTANCE_TEST,
            strategy_id=ACCEPTANCE_STRATEGY_ID,
            strategy_version=plan.version,
            artifact_sha256=source_sha256(
                (_PACKAGE / "components.py", _PACKAGE / "composition.py", _PACKAGE / "acceptance.py")
            ),
            config_sha256=hashlib.sha256(canonical_json(plan.parameters())).hexdigest(),
            declared_status=ValidationStatus.DRAFT,
            horizon=StrategyHorizon.SCALP,
        )

    @property
    def ref(self) -> StrategyRef:
        return self._ref

    @property
    def timeframe(self) -> Timeframe:
        return self.plan.timeframe

    @property
    def timeframes(self) -> tuple[Timeframe, ...]:
        return (self.plan.timeframe,)

    @property
    def history(self) -> int:
        """Barres lues : celles de l'amplitude moyenne, puis la barre de décision."""
        return self.plan.lookback + 1

    def on_bar(self, view: MarketReader, book: ExposureReader) -> Sequence[TradeIntent]:
        plan = self.plan
        slot = plan.slot(view.now)
        if slot is None or plan.symbol not in view.symbols or book.has_exposure(plan.symbol):
            return []
        bars = view.bars(plan.symbol, plan.timeframe, self.history)
        check_origin(self.context.data_origin, bars)
        if len(bars) != self.history or bars[-1].open_time_utc + plan.step != view.now:
            return []  # barre de décision absente : le créneau est perdu, jamais rejoué
        with localcontext(DECIMAL_CONTEXT):
            intent = self._intent(view.now, slot, bars)
        return [] if intent is None else [intent]

    def _intent(self, now: datetime, slot: int, bars: Sequence[Bar]) -> TradeIntent | None:
        plan = self.plan
        width = average_range(bars[:-1])
        close, quantum = bars[-1].close, price_quantum(bars)
        side = plan.side(slot)
        sign = 1 if side is Side.BUY else -1
        stop = (close - sign * width * plan.stop_ranges).quantize(quantum)
        target = (close + sign * width * plan.target_ranges).quantize(quantum)
        # Amplitude nulle, ou distance dégénérée après arrondi : pas d'ordre plutôt qu'un niveau faux.
        if min(stop, target) <= 0 or sign * (close - stop) <= 0 or sign * (target - close) <= 0:
            return None
        ref = self._ref
        key = (ref.strategy_id, ref.strategy_version, ref.config_sha256, ref.artifact_sha256)
        where = (self.context.account_ref, self.context.mode.value, plan.symbol, now.isoformat())
        return TradeIntent(
            intent_id=uuid.uuid5(ACCEPTANCE_NAMESPACE, "|".join((*key, *where))),
            created_at=now,
            expires_at=now + plan.step,
            account_ref=self.context.account_ref,
            mode=self.context.mode,
            symbol=plan.symbol,
            side=side,
            order_type=OrderType.MARKET,
            stop_loss=stop,
            take_profit=target,
            source=ref,
            rationale=(
                f"ordre de recette technique {ref.strategy_id} {ref.strategy_version}, créneau {slot} : "
                "aucun signal de marché, aucune attente de gain"
            ),
            data_origin=self.context.data_origin,
        )
