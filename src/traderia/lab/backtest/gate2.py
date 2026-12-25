"""Porte 2 (REFERENCE § 16) : critères préenregistrés d'entrée en démo, sans test de significativité.

- **G1** : gain net positif après coûts (scénario ``REALISTIC``, somme des ``net_pnl``, devise du compte) ;
- **G2** : gain net encore positif avec des spreads multipliés par au moins 1,5 (scénario ``SPREAD_STRESS``, jugé sur
  ses propres trades ; un multiplicateur plus faible est refusé) ;
- **G3** : gain net positif sur au moins deux des trois sous-périodes ; les sous-périodes sont les trois tiers de la
  région lue, en jours de trading entiers, fixés par la région avant toute lecture (``gate2_subperiods``) ; une
  position compte dans le tiers de sa dernière fermeture ;
- **G4** : au moins 150 trades (positions fermées ; une position fermée en plusieurs fois compte pour une) ;
- **G5** : historique externe ou XM. La provenance se lit dans le résultat de backtest (la plus faible de ses
  ``data_origins``), jamais dans un argument : aucun appelant ne peut la déclarer. Un résultat à coûts déclarés, non
  mesurés (``COSTS_BASIS_KEY``) ne tient jamais ce critère, quels que soient ses gains.

Le rapport n'admet rien. Même les cinq critères tenus, l'entrée en démo (``DEMO_ADMITTED``) reste une décision du
propriétaire, qui cite ses expériences. Le rapport porte sa provenance en tête (règle 8) : un résultat ``SIMULATED`` ou
``EXTERNAL_HISTORICAL`` n'est jamais une mesure XM.

Sur des barres XM, quels que soient les coûts, le texte ne donne que le nombre de trades s'il y en a moins de 30 dans un
scénario ou dans un tiers de la région (``amounts_withheld``). Les champs du rapport gardent les valeurs, et
``all_met`` ne change pas. À coûts déclarés, le texte porte les mentions de la voie.

Limite : le rapport ne voit pas les barres. Le moteur prend le spread de chaque barre, jamais sous le plancher de
l'instrument ; un jeu sans spread mesuré ne prouve donc pas G2, et le texte le rappelle toujours.

Précondition de profondeur (``gate2_region``), plus stricte que les critères et sans rien en relâcher : la région lue
est le bloc contigu d'avant la période déjà vue par le cadrage, d'au moins 520 jours de trading, comptés du lundi au
vendredi (``gate2_depth``).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from itertools import pairwise
from typing import Final, Literal
from uuid import UUID

from traderia.core.contracts import DataOrigin
from traderia.core.contracts.lab import MIN_STRESS_SPREAD_MULTIPLIER, weakest_origin
from traderia.lab.validation import Segment, Subperiod, TradingCalendar, day_end, day_start

from .errors import BacktestError
from .instruments import SWAP_MODE_0_NOTE
from .metrics import r_values, trade_count
from .records import TradeRecord
from .runner import COSTS_BASIS_KEY, DECLARED_COSTS_MENTIONS, SWAP_UNIT_KEY, BacktestReport

GATE2_MIN_TRADES: Final = 150
GATE2_SUBPERIODS: Final = 3
GATE2_MIN_POSITIVE_SUBPERIODS: Final = 2
GATE2_SOURCES: Final = frozenset({DataOrigin.EXTERNAL_HISTORICAL, DataOrigin.XM_DEMO, DataOrigin.XM_REAL})
"""Données admises par la porte 2 : historique externe ou XM."""
GATE2_EXPOSED_FROM: Final = datetime(2025, 1, 1, tzinfo=UTC)
"""Début de la période déjà vue par le cadrage, sous embargo : expositions déclarées pour EURUSD dans
``research/declarations/cadrage-ftmo.yaml`` (prix du 2025-01-01 au 2026-05-17, coûts jusqu'au 2026-05-25). Ne change que
par décision du propriétaire, jamais par un paramètre ; un test la relie à cette déclaration."""
GATE2_MIN_DEPTH_TRADING_DAYS: Final = 520
"""Profondeur minimale du bloc d'avant ``GATE2_EXPOSED_FROM`` : deux ans, comptés par ``gate2_depth``."""
MIN_TRADES_FOR_AMOUNTS: Final = 30
"""Sous ce nombre de trades, un montant lu sur des barres XM laisserait approcher un trade isolé : il est retenu."""
_XM_ORIGINS: Final = frozenset({DataOrigin.XM_DEMO, DataOrigin.XM_REAL})
AMOUNTS_WITHHELD: Final = "Montants retenus : moins de 30 trades dans un scénario ou dans un tiers de la région."
_SATURDAY: Final = 5  # ``date.weekday()``

Gate2Code = Literal["G1_NET_AFTER_COSTS", "G2_SPREAD_STRESS", "G3_SUBPERIODS", "G4_MIN_TRADES", "G5_DATA_SOURCE"]
_WITHOUT_GAIN: Final[frozenset[Gate2Code]] = frozenset({"G4_MIN_TRADES", "G5_DATA_SOURCE"})

_BANNERS: Final = {
    DataOrigin.SIMULATED: "données simulées, preuve technique du circuit, jamais une mesure XM",
    DataOrigin.EXTERNAL_HISTORICAL: "historique externe, jamais une mesure XM",
    DataOrigin.XM_DEMO: "compte de démo XM, jamais une mesure du réel",
    DataOrigin.XM_REAL: "compte réel XM",
}
SPREAD_NOTE: Final = (
    "spread : celui des barres, jamais sous le plancher de l'instrument ; un jeu sans spread mesuré ne prouve pas G2"
)


class Gate2Error(BacktestError):
    """Évaluation impossible : sous-périodes, région ou scénario contraires aux critères préenregistrés."""


def mentions_lines(mentions: Sequence[str]) -> list[str]:
    """Ligne des mentions de la voie à coûts déclarés ; aucune ailleurs."""
    return [f"Mentions : {' ; '.join(mentions)}."] if mentions else []


@dataclass(frozen=True, slots=True)
class Gate2Criterion:
    code: Gate2Code
    met: bool
    detail: str


@dataclass(frozen=True, slots=True)
class Gate2Report:
    """Constat des cinq critères ; aucune méthode ne change un statut."""

    experiment_id: UUID
    result_id: UUID
    data_origin: DataOrigin
    subperiods: tuple[Subperiod, ...]
    n_trades: int
    net_realistic: Decimal
    net_spread_stress: Decimal
    spread_multiplier: Decimal
    subperiod_net: tuple[Decimal, ...]
    mean_r: float | None
    criteria: tuple[Gate2Criterion, ...]
    amounts_withheld: bool  # barres XM et trop peu de trades : le texte n'en donne que le nombre
    mentions: tuple[str, ...]  # celles de la voie à coûts déclarés ; vide ailleurs

    @property
    def all_met(self) -> bool:
        return all(criterion.met for criterion in self.criteria)

    def text(self) -> str:
        """Rapport en français ; la première ligne dit la provenance. Montants retenus : G1 à G3 et le total des
        critères se taisent aussi, car ils diraient le signe d'un gain."""
        mean_r = "—" if self.mean_r is None else f"{self.mean_r:.3f}"
        average = "" if self.amounts_withheld else f" ; R moyen (affiché seulement) : {mean_r}"
        shown = [c for c in self.criteria if not self.amounts_withheld or c.code in _WITHOUT_GAIN]
        lines = [
            f"Provenance des données : {self.data_origin.value} ({_BANNERS[self.data_origin]}).",
            *mentions_lines(self.mentions),
            f"Porte 2 (REFERENCE § 16) : expérience {self.experiment_id}, résultat {self.result_id}.",
            f"Trades : {self.n_trades}{average}.",
        ]
        lines += [f"- {c.code} : {'tenu' if c.met else 'non tenu'} ({c.detail})." for c in shown]
        lines += [
            AMOUNTS_WITHHELD
            if self.amounts_withheld
            else f"Critères tenus : {sum(c.met for c in self.criteria)} sur {len(self.criteria)}.",
            SPREAD_NOTE + ".",
            "Aucune admission : l'entrée en démo est une décision du propriétaire, jamais de ce rapport.",
        ]
        return "\n".join(lines)


def gate2_depth(calendar: TradingCalendar, start: datetime, end: datetime) -> int:
    """Profondeur de ``[start, end)`` : jours entiers du calendrier, du lundi au vendredi en UTC. Le marché ouvre le
    dimanche soir en UTC, et ces quelques heures appartiennent à la séance du lundi : compter le dimanche ferait de 520
    jours environ vingt mois, pas deux ans. Seul ce décompte écarte le dimanche ; les tiers gardent le calendrier."""
    return sum(day.weekday() < _SATURDAY for day in calendar.within(start, end))


def gate2_region(calendar: TradingCalendar) -> tuple[datetime, datetime]:
    """Région lue par la porte 2 : du premier jour de trading du jeu jusqu'à ``GATE2_EXPOSED_FROM`` (ou jusqu'au minuit
    qui suit son dernier jour, s'il finit avant). Le bloc d'après la période déjà vue n'est jamais ajouté : la région
    est contiguë. Moins de ``GATE2_MIN_DEPTH_TRADING_DAYS`` jours de trading (``gate2_depth``) : refus."""
    start = day_start(calendar.days[0])
    end = min(GATE2_EXPOSED_FROM, day_end(calendar.days[-1]))
    count = gate2_depth(calendar, start, end) if start < end else 0
    if count < GATE2_MIN_DEPTH_TRADING_DAYS:
        raise Gate2Error(
            f"profondeur insuffisante pour la porte 2 : {count} jours de trading avant "
            f"{GATE2_EXPOSED_FROM:%Y-%m-%d}, {GATE2_MIN_DEPTH_TRADING_DAYS} au moins"
        )
    return start, end


def gate2_subperiods(calendar: TradingCalendar, start: datetime, end: datetime) -> tuple[Subperiod, ...]:
    """Les trois tiers contigus de ``[start, end)``, au même nombre de jours de trading entiers (le reste va au
    dernier). Fixés par la région seule : ils sont connus avant toute lecture des résultats."""
    days = calendar.within(start, end)
    if len(days) < GATE2_SUBPERIODS:
        raise Gate2Error("trois sous-périodes : au moins trois jours de trading entiers dans la région")
    size = len(days) // GATE2_SUBPERIODS
    first, second = day_start(days[size]), day_start(days[2 * size])
    return (
        Subperiod(label="1/3", segment=Segment(start=start, end=first, trading_days=size)),
        Subperiod(label="2/3", segment=Segment(start=first, end=second, trading_days=size)),
        Subperiod(label="3/3", segment=Segment(start=second, end=end, trading_days=len(days) - 2 * size)),
    )


def _positions(trades: Sequence[TradeRecord], start: datetime, end: datetime) -> list[tuple[datetime, Decimal]]:
    """(dernière fermeture, gain net) par position ; une fermeture hors de ``[start, end]`` est refusée."""
    grouped: dict[int, list[TradeRecord]] = defaultdict(list)
    for trade in trades:
        grouped[trade.ticket].append(trade)
    positions = []
    for items in grouped.values():
        closed_at = max(item.closed_at for item in items)
        if not start <= closed_at <= end:
            raise Gate2Error(f"trade {items[0].ticket} fermé le {closed_at.isoformat()}, hors de la région lue")
        positions.append((closed_at, sum((item.net_pnl for item in items), Decimal(0))))
    return sorted(positions, key=lambda position: position[0])


def _check_subperiods(subperiods: Sequence[Subperiod], start: datetime, end: datetime) -> None:
    if len(subperiods) != GATE2_SUBPERIODS:
        raise Gate2Error(f"porte 2 : trois sous-périodes exactement ({len(subperiods)} reçues)")
    contiguous = all(a.segment.end == b.segment.start for a, b in pairwise(subperiods))
    if subperiods[0].segment.start != start or subperiods[-1].segment.end != end or not contiguous:
        raise Gate2Error("porte 2 : les sous-périodes sont les trois tiers contigus de la région lue")


def _spread_multiplier(report: BacktestReport) -> Decimal:
    found = [s for s in report.result.cost_scenarios if s.scenario == "SPREAD_STRESS"]
    if len(found) != 1 or "SPREAD_STRESS" not in report.outcomes:
        raise Gate2Error("porte 2 : scénario SPREAD_STRESS absent du résultat")
    multiplier = found[0].spread_multiplier
    if multiplier < MIN_STRESS_SPREAD_MULTIPLIER:
        raise Gate2Error(f"spreads multipliés par {multiplier} : la porte 2 exige au moins 1,5")
    if report.outcomes["SPREAD_STRESS"].scenario.spread_multiplier != multiplier:
        raise Gate2Error("porte 2 : multiplicateur du résultat différent de celui de la simulation")
    return multiplier


def assess_gate2(report: BacktestReport, subperiods: Sequence[Subperiod]) -> Gate2Report:
    """Évalue les cinq critères sur ``report`` ; ``subperiods`` vient de ``gate2_subperiods`` sur la région lue."""
    start, end = report.exposure.start, report.exposure.end
    _check_subperiods(subperiods, start, end)
    multiplier = _spread_multiplier(report)
    if "REALISTIC" not in report.outcomes:
        raise Gate2Error("porte 2 : scénario REALISTIC absent")
    realistic_trades = report.outcomes["REALISTIC"].trades
    realistic = _positions(realistic_trades, start, end)
    stressed = _positions(report.outcomes["SPREAD_STRESS"].trades, start, end)

    by_period = [Decimal(0)] * GATE2_SUBPERIODS
    counts = [0] * GATE2_SUBPERIODS
    for closed_at, net in realistic:
        index = max(i for i, period in enumerate(subperiods) if period.segment.start <= closed_at)
        by_period[index] += net
        counts[index] += 1
    net_realistic = sum((net for _, net in realistic), Decimal(0))
    net_stress = sum((net for _, net in stressed), Decimal(0))
    positive = sum(net > 0 for net in by_period)
    origin = weakest_origin(report.result.data_origins)
    declared_costs = COSTS_BASIS_KEY in report.result.metrics
    reserve = (SWAP_MODE_0_NOTE,) if SWAP_UNIT_KEY in report.result.metrics else ()
    values = r_values(realistic_trades)
    fewest = min(*counts, *(trade_count(outcome) for outcome in report.outcomes.values()))
    on_xm_bars = not _XM_ORIGINS.isdisjoint(report.result.data_origins)  # une seule provenance XM suffit

    criteria = (
        Gate2Criterion("G1_NET_AFTER_COSTS", net_realistic > 0, f"gain net {net_realistic}"),
        Gate2Criterion("G2_SPREAD_STRESS", net_stress > 0, f"gain net {net_stress}, spreads × {multiplier}"),
        Gate2Criterion(
            "G3_SUBPERIODS",
            positive >= GATE2_MIN_POSITIVE_SUBPERIODS,
            f"{positive} tiers positifs sur 3 : " + " ; ".join(str(net) for net in by_period),
        ),
        Gate2Criterion("G4_MIN_TRADES", len(realistic) >= GATE2_MIN_TRADES, f"{len(realistic)} trades, 150 au moins"),
        Gate2Criterion(
            "G5_DATA_SOURCE",
            origin in GATE2_SOURCES and not declared_costs,
            f"provenance {origin.value}" + (", coûts déclarés, non mesurés" if declared_costs else ""),
        ),
    )
    return Gate2Report(
        experiment_id=report.result.experiment_id,
        result_id=report.result.result_id,
        data_origin=origin,
        subperiods=tuple(subperiods),
        n_trades=len(realistic),
        net_realistic=net_realistic,
        net_spread_stress=net_stress,
        spread_multiplier=multiplier,
        subperiod_net=tuple(by_period),
        mean_r=sum(values) / len(values) if values else None,
        criteria=criteria,
        amounts_withheld=on_xm_bars and fewest < MIN_TRADES_FOR_AMOUNTS,
        mentions=(*DECLARED_COSTS_MENTIONS, *reserve) if declared_costs else (),
    )
