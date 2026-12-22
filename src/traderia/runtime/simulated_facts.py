"""Faits de contrôle du service **simulé** : intégrité, calendrier, coûts et spread de référence (ADR 0044).

Ces trois faits n'ont pas de producteur ailleurs. Sans eux, le contrôle refuse toute entrée ; avec eux, ses règles et
ses âges maximaux restent les mêmes. Règles communes :

- une base d'un autre type que ``SIMULATION`` refuse la construction ;
- un fait inconnu vaut ``None``, jamais une valeur par défaut ;
- l'heure d'un fait est celle de ce qui l'établit : début de la vérification, date déclarée, clôture de la dernière
  barre. Jamais l'heure de la lecture.

**Intégrité.** ``check`` vérifie la base entière ; la boucle du service l'appelle au démarrage, puis à la période de la
configuration. Un problème trouvé interdit tout nouveau risque. Une vérification jamais faite, en échec, ou à qui une
table est cachée donne ``None``, et un nouveau passage efface d'abord le résultat précédent. Les tables de
``UNVERIFIED_TABLES`` ne sont pas vérifiées (``docs/runbook/faits-simules.md``).

**Calendrier.** La déclaration est relue à chaque fois : retirée ou refaite, elle compte aussitôt. ``None`` si la
fenêtre d'annonces la plus large sort de la période déclarée.

**Coûts.** La commission se lit sur le symbole donné au courtier factice, qui la prend à l'ouverture puis à la clôture.
Une autre valeur que celle de la configuration refuse le démarrage. Le swap n'est pas compté.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from statistics import median
from typing import Final, Protocol

from sqlalchemy.exc import SQLAlchemyError

from traderia.config.loading import ConfigError
from traderia.config.simulation_control import SimulatedCost, SimulationControl, load_declared_calendar
from traderia.control.risk.assemble import CalendarReading, IntegrityReading, SymbolMeasures
from traderia.core.contracts import Bar, DataOrigin
from traderia.core.contracts.market import Timeframe
from traderia.core.ports import TIMEFRAME_SECONDS, Clock
from traderia.core.provenance import EnvironmentKind
from traderia.mt5.fake_broker import FakeSymbol
from traderia.observability.logging import get_logger
from traderia.storage.chained_log import ChainIntegrityError
from traderia.storage.db.backup import IntegrityReport

_log = get_logger(__name__)

UNVERIFIED_TABLES: Final = frozenset({"model_calls"})
"""Contrats que ``tia_control`` ne lit pas : appels de modèles, sans effet sur un ordre ni sur le registre."""


class SimulatedFactsRefusedError(RuntimeError):
    """Faits simulés demandés hors d'une simulation, ou qui ne décrivent pas le marché du courtier factice."""


class ClosedBars(Protocol):
    def closed_bars(self, symbol: str, timeframe: Timeframe, *, until: datetime, count: int) -> tuple[Bar, ...]:
        """Au plus ``count`` barres closes à ``until``, de la plus ancienne à la plus récente."""
        ...


def _simulation_only(environment: EnvironmentKind) -> None:
    if environment is not EnvironmentKind.SIMULATION:
        raise SimulatedFactsRefusedError("faits simulés : base de type SIMULATION exigée")


def check_same_market(config: SimulationControl, *, account_ref: str, symbols: frozenset[str]) -> None:
    """Le compte et les symboles sont ceux du marché simulé que lisent le producteur et le courtier factice."""
    if config.account_ref != account_ref:
        raise SimulatedFactsRefusedError("faits simulés : compte différent de celui du marché simulé")
    if {cost.symbol for cost in config.costs} != symbols:
        raise SimulatedFactsRefusedError("faits simulés : symboles différents de ceux du marché simulé")


class SimulatedIntegrity:
    def __init__(
        self,
        *,
        environment: EnvironmentKind,
        verify: Callable[[], IntegrityReport],
        hidden_tables: Callable[[], frozenset[str]],
        clock: Clock,
    ) -> None:
        _simulation_only(environment)
        self._verify = verify
        self._hidden_tables = hidden_tables
        self._clock = clock
        self._last: IntegrityReading | None = None

    def check(self) -> None:
        self._last = None
        started = self._clock.now()
        try:
            hidden = self._hidden_tables() - UNVERIFIED_TABLES
            report = self._verify()
        except (SQLAlchemyError, ChainIntegrityError, OSError) as error:
            code = getattr(getattr(error, "orig", None), "sqlstate", None)  # le code de la base, jamais son texte
            _log.error("runtime.integrity_unknown", error_type=type(error).__name__, sqlstate=code)
            return
        if hidden:
            _log.error("runtime.integrity_unknown", hidden_tables=sorted(hidden))
            return
        if not report.allows_new_risk:
            _log.critical("runtime.integrity_broken", problems=len(report.problems))
        self._last = IntegrityReading(allows_new_risk=report.allows_new_risk, checked_at=started)

    def reading(self) -> IntegrityReading | None:
        return self._last


class SimulatedCalendar:
    def __init__(self, *, environment: EnvironmentKind, path: Path, config: SimulationControl, clock: Clock) -> None:
        _simulation_only(environment)
        self._path = path
        self._margin = timedelta(minutes=config.calendar_coverage_margin_minutes)
        self._clock = clock

    def reading(self) -> CalendarReading | None:
        try:
            declared = load_declared_calendar(self._path)
        except (ConfigError, UnicodeDecodeError) as error:
            _log.warning("runtime.calendar_unknown", error_type=type(error).__name__)
            return None
        now = self._clock.now()
        if not declared.covered_from <= now - self._margin <= now + self._margin <= declared.covered_until:
            _log.warning("runtime.calendar_not_covered", covered_until=declared.covered_until.isoformat())
            return None
        return CalendarReading(captured_at=declared.declared_at, events=())


class SimulatedMeasures:
    def __init__(
        self,
        *,
        environment: EnvironmentKind,
        config: SimulationControl,
        broker_symbols: Iterable[FakeSymbol],
        bars: ClosedBars,
        clock: Clock,
    ) -> None:
        _simulation_only(environment)
        self._account_ref = config.account_ref
        self._costs = {cost.symbol: cost for cost in config.costs}
        self._commissions = {symbol.info.name: symbol.commission_per_lot for symbol in broker_symbols}
        if self._commissions != {name: cost.commission_per_lot for name, cost in self._costs.items()}:
            raise SimulatedFactsRefusedError("faits simulés : commissions différentes de celles du courtier factice")
        self._bars = bars
        self._clock = clock

    def measures(self, account_ref: str, symbols: frozenset[str]) -> Mapping[str, SymbolMeasures] | None:
        """``None`` pour un autre compte. Un symbole non déclaré, ou sans aucune barre, est absent du résultat."""
        if account_ref != self._account_ref:
            return None
        found = {name: self._measure(self._costs[name]) for name in sorted(symbols & self._costs.keys())}
        return {name: measure for name, measure in found.items() if measure is not None}

    def _measure(self, cost: SimulatedCost) -> SymbolMeasures | None:
        unit = cost.spread_timeframe
        bars = self._bars.closed_bars(cost.symbol, unit, until=self._clock.now(), count=cost.spread_bars)
        if any(bar.data_origin is not DataOrigin.SIMULATED for bar in bars):
            raise SimulatedFactsRefusedError(f"faits simulés : barre {cost.symbol} qui n'est pas SIMULATED")
        if not bars:
            _log.warning("runtime.measures_unknown", symbol=cost.symbol)
            return None
        commission = self._commissions[cost.symbol]
        enough = len(bars) >= cost.spread_min_bars
        return SymbolMeasures(
            account_ref=self._account_ref,
            symbol=cost.symbol,
            data_origin=DataOrigin.SIMULATED,
            measured_at=bars[-1].open_time_utc + timedelta(seconds=TIMEFRAME_SECONDS[unit]),
            cost_per_lot=commission + commission,  # à l'ouverture, puis à la clôture
            spread_reference_points=median(Decimal(bar.spread_points) for bar in bars) if enough else None,
        )


__all__ = [
    "UNVERIFIED_TABLES",
    "ClosedBars",
    "SimulatedCalendar",
    "SimulatedFactsRefusedError",
    "SimulatedIntegrity",
    "SimulatedMeasures",
    "check_same_market",
]
