"""Composition gardée d'une stratégie déterministe (jalon 2.5, incrément 2).

Garanties, par construction et non par contrôle après coup (règle absolue 6) :

- **stop et sortie obligatoires** : une proposition porte toujours une distance de stop et une distance d'objectif,
  posées chez le courtier dès l'entrée ;
- **aucun ajout** : aucune entrée sur un symbole déjà exposé (position ou ordre), donc ni grille ni moyenne à la
  baisse ;
- **aucun stop élargi** : une stratégie ne rend que des ``TradeIntent``, jamais une gestion de position ;
- **aucune taille** : ``requested_risk_fraction`` reste absent ; ni volume, ni résultat passé ne sont lisibles (le livre
  se réduit à ``has_exposure``), donc pas de martingale. Le Risk Engine décide seul ;
- **une décision par barre close** : elle se prend à l'instant exact de la clôture ; une barre manquante ne fait pas
  rejouer la précédente. Les identifiants d'intention en dérivent : mêmes barres, mêmes intentions ;
- **aucune provenance forgée** : une intention de provenance XM ne se construit pas sur des barres d'une autre
  provenance (règle absolue 8) ; aucun contexte en mode réel (ADR 0026).
"""

from __future__ import annotations

import hashlib
import uuid
from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from pathlib import Path
from typing import ClassVar, Final, Literal, Protocol, cast

from pydantic import JsonValue

from traderia.core.contracts import (
    Approach,
    Bar,
    DataOrigin,
    OrderType,
    Side,
    StrategyHorizon,
    StrategyRef,
    Tick,
    TradeIntent,
    TradingMode,
    ValidationStatus,
)
from traderia.core.contracts.enums import execution_origin_allowed
from traderia.core.contracts.lab import ParameterBound, StrategyComponent, StrategySpec
from traderia.core.contracts.market import Timeframe
from traderia.core.ports import TIMEFRAME_SECONDS
from traderia.core.safety import REAL_TRADING_AVAILABLE
from traderia.core.signing import canonical_json

from .components import COMPONENTS, STOP_COMPONENTS, TARGET_COMPONENTS, price_quantum

INTENT_NAMESPACE: Final = uuid.UUID("6f0b7a52-2c0e-5d0b-9b53-3a1f3f2f7c11")
DECIMAL_CONTEXT: Final = Context(prec=34, rounding=ROUND_HALF_EVEN)
"""Précision fixe : un niveau ne dépend jamais du contexte décimal de l'appelant."""


class CompositionError(ValueError):
    """Composition refusée, avec toutes ses raisons."""

    def __init__(self, refusals: Sequence[str]) -> None:
        self.refusals = tuple(refusals)
        super().__init__(" ; ".join(self.refusals))


class StrategyDataError(ValueError):
    """Barres impropres à la décision demandée (provenance incompatible avec le contexte)."""


class MarketReader(Protocol):
    """Barres closes à ``now``, de la plus ancienne à la plus récente. ``now`` est l'instant de la décision : celui
    d'une clôture de barre, jamais l'heure murale de l'appel."""

    @property
    def now(self) -> datetime: ...

    @property
    def symbols(self) -> tuple[str, ...]: ...

    def bars(self, symbol: str, timeframe: Timeframe, count: int | None = None) -> tuple[Bar, ...]: ...

    def quote(self, symbol: str) -> Tick | None:
        """Cotation exécutable du symbole à ``now`` (demande pour un achat, offre pour une vente), ou rien. Live et
        courtier factice : le dernier tick ; backtest : la dernière barre close et le spread du scénario, jamais un
        prix postérieur à ``now`` (la vue du backtest lève ``LookAheadError`` sinon).

        Une stratégie ancrée sur l'exécution refuse une cotation antérieure à ``now`` et accepte celle datée de
        ``now`` ou après. En direct, l'appelant décide donc au premier tick reçu à la clôture ou après, en attendant
        au plus ``quote_max_age_seconds`` ; sans tick dans ce délai, aucune entrée sur cette barre. Un appel à heure
        fixe sans tick depuis la clôture n'entrerait pas, sans que rien ne le signale."""
        ...


Anchor = Literal["CLOSE", "EXECUTION"]
"""Point de départ des distances d'une proposition. ``EXECUTION`` : la cotation exécutable lue à la décision, à
laquelle l'ordre au marché s'exécute ; le stop conçu est alors celui de l'entrée. ``CLOSE`` : la clôture de la barre
(l'offre), sans cotation. Un objectif absolu, comme la moyenne de mean-reversion, se donne par
``Proposal.target_price`` et ne suit pas l'ancre."""


class ExposureReader(Protocol):
    """Seule question qu'une stratégie pose au livre : ni prix d'entrée, ni volume, ni résultat."""

    def has_exposure(self, symbol: str) -> bool: ...


@dataclass(frozen=True, slots=True)
class IntentContext:
    """Destination des intentions, fixée par l'appelant, jamais par la stratégie."""

    account_ref: str
    mode: TradingMode
    data_origin: DataOrigin

    def __post_init__(self) -> None:
        if self.mode is TradingMode.REAL and not REAL_TRADING_AVAILABLE:
            raise CompositionError(["contexte en mode réel refusé (ADR 0026)"])
        if not execution_origin_allowed(self.mode, self.data_origin):
            raise CompositionError([f"provenance {self.data_origin} incohérente avec le mode {self.mode}"])


@dataclass(frozen=True, slots=True)
class Proposal:
    """Entrée au marché : le stop et l'objectif n'ont pas de valeur par défaut, ils ne s'oublient pas. L'objectif est
    une distance depuis l'ancre (``target_distance``) ou un niveau absolu (``target_price``) : exactement l'un des
    deux."""

    side: Side
    stop_distance: Decimal
    target_distance: Decimal | None
    rationale: str
    anchor: Anchor = "CLOSE"
    target_price: Decimal | None = None

    def __post_init__(self) -> None:
        if (self.target_distance is None) == (self.target_price is None):
            raise CompositionError(
                ["objectif : une distance depuis l'ancre ou un niveau absolu, exactement l'un des deux"]
            )


def check_origin(origin: DataOrigin, bars: Iterable[Bar]) -> None:
    """Une intention ``SIMULATED`` se décide sur toute barre ; toute autre provenance exige des barres identiques."""
    if origin is not DataOrigin.SIMULATED and any(b.data_origin is not origin for b in bars):
        raise StrategyDataError(f"intention {origin} demandée sur des barres d'une autre provenance")


def composition_refusals(components: Iterable[StrategyComponent]) -> list[str]:
    """Raisons de refuser une composition : liste fermée, un signal, une entrée, un stop, un objectif."""
    items = list(components)
    refusals = [
        f"composant {c.component_id} {c.component_version} ({c.role}) hors de la liste fermée"
        for c in items
        if COMPONENTS.get(c.component_id) != c
    ]
    ids = [c.component_id for c in items]
    if len(set(ids)) != len(ids):
        refusals.append("composant en double")
    for label, count in (
        ("signal", sum(c.role == "SIGNAL" for c in items)),
        ("entrée", sum(c.role == "ENTRY" for c in items)),
        ("stop serveur", sum(i in STOP_COMPONENTS for i in ids)),
        ("objectif", sum(i in TARGET_COMPONENTS for i in ids)),
    ):
        if count != 1:
            refusals.append(f"exactement un composant {label} attendu, {count} trouvé(s)")
    return refusals


@dataclass(frozen=True, slots=True)
class StrategyDefinition:
    """Ce que le code présent sait exécuter : règles, composants et domaine des paramètres."""

    strategy_id: str
    family: str  # famille d'essais, partagée par toute stratégie de même signal : jamais déduite du nom
    description: str
    component_ids: tuple[str, ...]
    parameter_space: tuple[ParameterBound, ...]
    defaults: Mapping[str, JsonValue]
    universe_rule: str
    entry_rules: str
    exit_rules: str
    stop_rule: str
    horizon: StrategyHorizon
    typical_holding: str
    components: tuple[StrategyComponent, ...] = field(init=False)

    def __post_init__(self) -> None:
        unknown = [i for i in self.component_ids if i not in COMPONENTS]
        if unknown:
            raise CompositionError([f"composant {i} hors de la liste fermée" for i in unknown])
        components = tuple(COMPONENTS[i] for i in self.component_ids)
        refusals = composition_refusals(components)
        if refusals:
            raise CompositionError(refusals)
        object.__setattr__(self, "components", components)

    def specification(
        self,
        *,
        version: str,
        created_at: datetime,
        created_by: Literal["LAB_AGENT", "OWNER", "DEVELOPER"] = "LAB_AGENT",
        parameters: Mapping[str, JsonValue] | None = None,
        parent_version: str | None = None,
        code_ref: str | None = None,
    ) -> StrategySpec:
        """Version de bibliothèque de cette définition. La famille d'essais est celle de la définition : toutes ses
        variantes s'y comptent."""
        return StrategySpec(
            strategy_id=self.strategy_id,
            version=version,
            family=self.family,
            approach=Approach.DETERMINISTIC,
            description=self.description,
            components=self.components,
            parameter_space=self.parameter_space,
            parameters=dict(self.defaults if parameters is None else parameters),
            universe_rule=self.universe_rule,
            entry_rules=self.entry_rules,
            exit_rules=self.exit_rules,
            stop_rule=self.stop_rule,
            horizon=self.horizon,
            typical_holding=self.typical_holding,
            created_at=created_at,
            created_by=created_by,
            parent_version=parent_version,
            code_ref=code_ref,
        )

    def refusals(self, spec: StrategySpec) -> list[str]:
        """Raisons pour lesquelles le code présent n'exécute pas ``spec`` : toute règle doit être identique."""
        expected = self.specification(version=spec.version, created_at=spec.created_at, parameters=spec.parameters)
        differing = [
            name
            for name in type(spec).model_fields
            if name not in _HISTORY_FIELDS and getattr(spec, name) != getattr(expected, name)
        ]
        refusals = [f"{spec.strategy_id} {spec.version} : {n} diffère du code présent" for n in differing]
        return refusals + composition_refusals(spec.components)


_HISTORY_FIELDS: Final = frozenset({"created_by", "parent_version", "code_ref", "evidence_experiment_ids"})


def source_sha256(paths: Iterable[Path]) -> str:
    """Empreinte des sources, indépendante des fins de ligne de l'extraction git."""
    digest = hashlib.sha256()
    for path in paths:
        digest.update(path.name.encode() + b"\0" + path.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return digest.hexdigest()


_PACKAGE: Final = Path(__file__).resolve().parent


class DeterministicStrategy(ABC):
    """Stratégie composée. Satisfait aussi l'interface du moteur de backtest : le même objet sert partout."""

    definition: ClassVar[StrategyDefinition]
    module_file: ClassVar[str]

    def __init__(self, spec: StrategySpec, context: IntentContext) -> None:
        refusals = self.definition.refusals(spec)
        if refusals:
            raise CompositionError(refusals)
        self.spec = spec
        self.context = context
        # str() d'un flottant est sa forme la plus courte : 1.5 devient exactement Decimal("1.5").
        self._numbers = {
            name: Decimal(str(value))
            for name, value in spec.parameters.items()
            if isinstance(value, int | float) and not isinstance(value, bool)
        }
        self._ref = StrategyRef(
            approach=spec.approach,
            strategy_id=spec.strategy_id,
            strategy_version=spec.version,
            artifact_sha256=source_sha256(
                (_PACKAGE / "components.py", _PACKAGE / "composition.py", _PACKAGE / self.module_file)
            ),
            config_sha256=hashlib.sha256(
                canonical_json({n: self._numbers.get(n, v) for n, v in spec.parameters.items()})
            ).hexdigest(),
            declared_status=ValidationStatus.DRAFT,
            horizon=spec.horizon,
        )

    @property
    def ref(self) -> StrategyRef:
        return self._ref

    @property
    @abstractmethod
    def timeframe(self) -> Timeframe:
        """Unité de temps de la décision."""

    @property
    def timeframes(self) -> tuple[Timeframe, ...]:
        """Toutes les unités de temps lues."""
        return (self.timeframe,)

    @property
    @abstractmethod
    def history(self) -> int:
        """Nombre de barres de ``timeframe`` nécessaires, dernière comprise."""

    @abstractmethod
    def propose(self, view: MarketReader, symbol: str, bars: Sequence[Bar]) -> Proposal | None:
        """Proposition à la clôture de ``bars[-1]`` ; ``bars`` compte exactement ``history`` barres."""

    def number(self, name: str) -> Decimal:
        return self._numbers[name]

    def read(self, view: MarketReader, symbol: str, timeframe: Timeframe, count: int) -> tuple[Bar, ...] | None:
        """Exactement ``count`` barres closes, ou rien ; provenance vérifiée."""
        bars = view.bars(symbol, timeframe, count)
        check_origin(self.context.data_origin, bars)
        return bars if len(bars) == count else None

    def on_bar(self, view: MarketReader, book: ExposureReader) -> Sequence[TradeIntent]:
        intents = []
        step = timedelta(seconds=TIMEFRAME_SECONDS[self.timeframe])
        with localcontext(DECIMAL_CONTEXT):
            for symbol in sorted(view.symbols):
                if book.has_exposure(symbol):
                    continue
                bars = self.read(view, symbol, self.timeframe, self.history)
                if bars is None or bars[-1].open_time_utc + step != view.now:
                    continue
                proposal = self.propose(view, symbol, bars)
                intent = None if proposal is None else self._intent(view, step, symbol, bars, proposal)
                if intent is not None:
                    intents.append(intent)
        return intents

    def _anchor(self, view: MarketReader, symbol: str, bars: Sequence[Bar], proposal: Proposal) -> Decimal | None:
        """Prix d'où partent les distances. Une cotation absente ou antérieure à la décision : aucune entrée."""
        if proposal.anchor == "CLOSE":
            return bars[-1].close
        tick = view.quote(symbol)
        if tick is None or tick.symbol != symbol or tick.time_utc < view.now:
            return None
        if self.context.data_origin is not DataOrigin.SIMULATED and tick.data_origin is not self.context.data_origin:
            raise StrategyDataError(
                f"intention {self.context.data_origin} demandée sur une cotation {tick.data_origin}"
            )
        return tick.ask if proposal.side is Side.BUY else tick.bid

    def _intent(
        self, view: MarketReader, step: timedelta, symbol: str, bars: Sequence[Bar], proposal: Proposal
    ) -> TradeIntent | None:
        now = view.now
        anchor = self._anchor(view, symbol, bars, proposal)
        if anchor is None:
            return None
        quantum = price_quantum(bars)
        sign = 1 if proposal.side is Side.BUY else -1
        stop = (anchor - sign * proposal.stop_distance).quantize(quantum)
        # Proposal garantit exactement l'un des deux : niveau absolu, ou distance depuis l'ancre.
        level = proposal.target_price
        target = (level if level is not None else anchor + sign * cast(Decimal, proposal.target_distance)).quantize(
            quantum
        )
        # Distance nulle ou négative, aussi après arrondi : pas d'entrée plutôt qu'un niveau dégénéré.
        if min(stop, target) <= 0 or sign * (anchor - stop) <= 0 or sign * (target - anchor) <= 0:
            return None
        key = (self._ref.strategy_id, self._ref.strategy_version, self._ref.config_sha256, self._ref.artifact_sha256)
        where = (self.context.account_ref, self.context.mode.value, symbol, now.isoformat())
        return TradeIntent(
            intent_id=uuid.uuid5(INTENT_NAMESPACE, "|".join((*key, *where))),
            created_at=now,
            expires_at=now + step,
            account_ref=self.context.account_ref,
            mode=self.context.mode,
            symbol=symbol,
            side=proposal.side,
            order_type=OrderType.MARKET,
            stop_loss=stop,
            take_profit=target,
            source=self._ref,
            rationale=proposal.rationale,
            data_origin=self.context.data_origin,
        )
