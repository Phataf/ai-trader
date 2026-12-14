"""Sélection déterministe : retenir au plus une option, ou s'abstenir en disant pourquoi (approche hybride).

L'abstention est le résultat par défaut. Agir exige que tout soit réuni : faits nécessaires présents et valides,
stratégie admise, échantillon suffisant, avantage net après coûts même à la borne basse, et avis expert favorable.

L'avis ne peut que **retirer** : la probabilité utilisée est la plus petite entre celle que mesure l'échantillon et
celle qu'annonce le modèle. Une annonce très optimiste ne change donc rien. Aucune taille n'est calculée
ici : le Risk Engine décide avec ses propres données et ne reçoit pas l'avis.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from traderia.agent.intelligence.facts import WITHHELD
from traderia.core.contracts.decisions import ConsideredOption
from traderia.core.contracts.enums import TradingMode, execution_origin_allowed
from traderia.core.contracts.intelligence import IntelligenceFact
from traderia.core.contracts.lab import weakest_origin

from .opinion import ExpertOpinion, OpinionFailure, OpinionFailureKind, OpinionOutcome, OptionOpinion, check_opinion
from .options import ADMITTED, Dossier, RequiredFact, StrategyOption


class Reason(StrEnum):
    NO_OPTION = "no-option"
    SNAPSHOT_EXPIRED = "snapshot-expired"
    STRATEGY_NOT_ADMITTED = "strategy-not-admitted"
    REGIME_UNAVAILABLE = "regime-unavailable"  # jusqu'au jalon 2.7
    FACT_MISSING = "fact-missing"
    FACT_STALE = "fact-stale"
    RIGHTS_NOT_ESTABLISHED = "rights-not-established"
    FACT_CONFLICTING = "fact-conflicting"
    CALENDAR_UNPROVEN = "calendar-unproven"
    SAMPLE_TOO_SMALL = "sample-too-small"
    ORIGIN_NOT_ALLOWED = "evidence-origin-not-allowed"
    NO_NET_EDGE = "no-net-edge"
    TOO_UNCERTAIN = "too-uncertain"
    OPINION_UNAVAILABLE = "opinion-unavailable"
    OPINION_BUDGET = "opinion-budget-exhausted"
    OPINION_INVALID = "opinion-invalid"
    OPINION_INVENTED_FACT = "opinion-invented-fact"
    OPINION_LATE = "opinion-late"
    OPINION_ESCALATED = "opinion-asks-for-human"
    OPINION_SILENT = "opinion-silent-on-option"
    EXPERT_REJECTED = "expert-rejected"
    LOWER_RANK = "lower-rank"


_FAILURES: dict[OpinionFailureKind, Reason] = {
    "UNAVAILABLE": Reason.OPINION_UNAVAILABLE,
    "BUDGET_EXHAUSTED": Reason.OPINION_BUDGET,
    "INVALID": Reason.OPINION_INVALID,
    "UNKNOWN_OPTION": Reason.OPINION_INVALID,
    "INVENTED_FACT": Reason.OPINION_INVENTED_FACT,
}


@dataclass(frozen=True, slots=True)
class SelectionRules:
    """Paramètres versionnés, entrés dans ``config_sha256`` de la décision. Valeurs d'étude hors ligne, non mesurées
    sur XM (hypothèse H-SELECT-01).

    ``calendar_regions`` donne les régions dont le calendrier doit être prouvé pour chaque instrument. C'est un réglage
    du moteur, jamais une déclaration de la stratégie ; un instrument absent de la liste n'est pas négocié."""

    version: str = "0.2.0"
    max_snapshot_age: timedelta = timedelta(minutes=5)
    max_opinion_delay: timedelta = timedelta(minutes=2)
    min_sample_trades: int = 100
    min_net_expected_r: Decimal = Decimal("0.05")
    confidence_z: Decimal = Decimal("1.2816")  # borne basse unilatérale à 90 %
    calendar_regions: tuple[tuple[str, tuple[str, ...]], ...] = ()

    def __post_init__(self) -> None:
        if min(self.max_snapshot_age, self.max_opinion_delay) <= timedelta(0) or self.min_sample_trades < 1:
            raise ValueError("durées et échantillon strictement positifs")
        if self.min_net_expected_r < 0 or self.confidence_z < 0:
            raise ValueError("les seuils ne peuvent pas accepter une espérance négative")
        symbols = [symbol for symbol, _ in self.calendar_regions]
        if len(set(symbols)) != len(symbols) or not all(regions for _, regions in self.calendar_regions):
            raise ValueError("une entrée par instrument, avec au moins une région")


@dataclass(frozen=True, slots=True)
class Selection:
    """Issue : ``chosen`` ou une abstention, avec un motif par option écartée."""

    chosen: StrategyOption | None
    probability: Decimal | None
    reasons: tuple[Reason, ...]  # motifs d'abstention ; vide si une option est retenue
    considered: tuple[ConsideredOption, ...]
    escalate: bool = False


def lower_probability(wins: int, trades: int, z: Decimal) -> Decimal:
    """Borne basse de Wilson."""
    n, p = Decimal(trades), Decimal(wins) / Decimal(trades)
    z2 = z * z
    spread = z * ((p * (1 - p) + z2 / (4 * n)) / n).sqrt()
    return max(Decimal(0), (p + z2 / (2 * n) - spread) / (1 + z2 / n))


def _fact_problem(required: RequiredFact, facts: Iterable[IntelligenceFact], at: datetime) -> Reason | None:
    found = [
        f
        for f in facts
        if f.kind == required.kind
        and (
            (f.name == required.name and f.subject.symbol == required.symbol)
            # un flux d'actualités absent ou incomplet atteint toute option qui a besoin d'actualités
            or (required.kind == "NEWS" and f.status == "MISSING")
        )
    ]
    if any(f.reason == WITHHELD for f in found):
        return Reason.RIGHTS_NOT_ESTABLISHED
    statuses = {f.status for f in found}
    if not found or "MISSING" in statuses:
        return Reason.CALENDAR_UNPROVEN if required.kind == "EVENT" else Reason.FACT_MISSING
    if "CONFLICTING" in statuses:
        return Reason.FACT_CONFLICTING
    if "STALE" in statuses or any(f.valid_until is not None and f.valid_until <= at for f in found):
        return Reason.FACT_STALE
    return None


def _calendar_problem(
    symbol: str, facts: Iterable[IntelligenceFact], rules: SelectionRules, at: datetime
) -> Reason | None:
    """Règle générale : toute option exige un calendrier prouvé, que sa stratégie le déclare ou non. Le contrôle des
    annonces du Risk Engine est distinct et reste entier."""
    regions = dict(rules.calendar_regions).get(symbol, ())
    known = tuple(facts)
    for region in regions:
        problem = _fact_problem(RequiredFact("EVENT", f"calendar-coverage-{region.lower()}"), known, at)
        if problem is not None:
            return problem
    return None if regions else Reason.CALENDAR_UNPROVEN


def screen(  # noqa: PLR0911 - un motif par sortie
    option: StrategyOption, dossier: Dossier, rules: SelectionRules, at: datetime
) -> Reason | None:
    """Contrôles sans IA. Une option déjà écartée ici ne justifie pas un appel de modèle."""
    if option.strategy.declared_status not in ADMITTED:
        return Reason.STRATEGY_NOT_ADMITTED
    if option.needs_regime:
        return Reason.REGIME_UNAVAILABLE
    origin = weakest_origin([option.evidence_origin, dossier.snapshot.data_origin])
    if not execution_origin_allowed(TradingMode.DEMO, origin):
        return Reason.ORIGIN_NOT_ALLOWED
    for required in option.required:
        problem = _fact_problem(required, dossier.snapshot.facts, at)
        if problem is not None:
            return problem
    problem = _calendar_problem(option.symbol, dossier.snapshot.facts, rules, at)
    if problem is not None:
        return problem
    if option.sample_trades < rules.min_sample_trades:
        return Reason.SAMPLE_TOO_SMALL
    if option.net_expected_r(option.measured_probability) < rules.min_net_expected_r:
        return Reason.NO_NET_EDGE
    low = lower_probability(option.sample_wins, option.sample_trades, rules.confidence_z)
    return Reason.TOO_UNCERTAIN if option.net_expected_r(low) <= 0 else None


def _expert_problem(option: StrategyOption, opinion: OptionOpinion | None, rules: SelectionRules) -> Reason | None:
    if opinion is None:
        return Reason.OPINION_SILENT
    if opinion.verdict == "REJECT":
        return Reason.EXPERT_REJECTED
    used = min(option.measured_probability, opinion.win_probability)
    return Reason.NO_NET_EDGE if option.net_expected_r(used) < rules.min_net_expected_r else None


def select(
    dossier: Dossier, outcome: OpinionOutcome, rules: SelectionRules, *, decided_at: datetime, opinion_delay: timedelta
) -> Selection:
    """Même dossier, même avis, mêmes règles et mêmes instants : même sélection."""
    if not dossier.options:
        return Selection(None, None, (Reason.NO_OPTION,), ())
    age = decided_at - dossier.snapshot.as_of
    if not timedelta(0) <= age <= rules.max_snapshot_age:
        return _refuse_all(dossier, Reason.SNAPSHOT_EXPIRED)
    screened = {o.option_id: screen(o, dossier, rules, decided_at) for o in dossier.options}
    if all(screened.values()):
        return _result(dossier, screened, {}, None)
    general, opinion = _general_problem(dossier, outcome, rules, opinion_delay)
    if general is not None:
        stopped = {k: v or general for k, v in screened.items()}
        return _result(dossier, stopped, {}, None, escalate=general is Reason.OPINION_ESCALATED)
    options = _by_id(dossier)
    opinions = {o.option_id: o for o in opinion.options} if opinion is not None else {}
    problems = {
        o.option_id: screened[o.option_id] or _expert_problem(o, opinions.get(o.option_id), rules)
        for o in dossier.options
    }
    used = {k: min(o.measured_probability, opinions[k].win_probability) for k, o in options.items() if k in opinions}
    eligible = [o for o in dossier.options if problems[o.option_id] is None]
    best = min(eligible, key=lambda o: (-o.net_expected_r(used[o.option_id]), o.option_id), default=None)
    return _result(dossier, problems, used, best)


def _by_id(dossier: Dossier) -> dict[str, StrategyOption]:
    return {o.option_id: o for o in dossier.options}


def _general_problem(
    dossier: Dossier, outcome: OpinionOutcome, rules: SelectionRules, delay: timedelta
) -> tuple[Reason | None, ExpertOpinion | None]:
    if isinstance(outcome, OpinionFailure):
        return _FAILURES[outcome.kind], None
    # contrôle refait ici : la sélection ne suppose pas que l'appelant a filtré l'avis
    checked = check_opinion(outcome, option_ids=_by_id(dossier), fact_ids=dossier.fact_ids)
    if isinstance(checked, OpinionFailure):
        return _FAILURES[checked.kind], None
    if not timedelta(0) <= delay <= rules.max_opinion_delay:
        return Reason.OPINION_LATE, None
    if checked.needs_human:
        return Reason.OPINION_ESCALATED, None
    return None, checked


def _refuse_all(dossier: Dossier, reason: Reason) -> Selection:
    return _result(dossier, {o.option_id: reason for o in dossier.options}, {}, None)


def _result(
    dossier: Dossier,
    problems: Mapping[str, Reason | None],
    used: dict[str, Decimal],
    best: StrategyOption | None,
    *,
    escalate: bool = False,
) -> Selection:
    considered = []
    for option in dossier.options:
        chosen = option is best
        why = "" if chosen else (problems[option.option_id] or Reason.LOWER_RANK).value
        probability = used.get(option.option_id, option.measured_probability)
        considered.append(
            ConsideredOption(
                option_id=option.option_id,
                strategy_id=option.strategy.strategy_id,
                strategy_version=option.strategy.strategy_version,
                horizon=option.strategy.horizon,
                symbol=option.symbol,
                side=option.side,
                estimated_win_probability=probability,
                expected_r=option.net_expected_r(probability),
                chosen=chosen,
                rejection_reason=why,
            )
        )
    reasons = () if best is not None else tuple(sorted({p for p in problems.values() if p is not None}))
    chance = used.get(best.option_id) if best is not None else None
    return Selection(best, chance, reasons, tuple(considered), escalate)
