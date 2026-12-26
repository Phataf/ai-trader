"""Plusieurs hypothèses de coûts dans un même rapport exploratoire : une référence, puis des scénarios défavorables.

Aucun coût XM n'est mesuré. Un résultat ne vaut donc que pour les coûts supposés, et ce rapport montre ce qu'il devient
quand ils montent. Il s'ajoute aux scénarios majorés de chaque backtest (``costs.py``), qui multiplient tous les coûts
ensemble : ici, chaque coût se choisit séparément.

- **Une hypothèse = une expérience** préenregistrée (``hypothesis_request``), qui cite la référence comme parente et
  compte comme un essai de sa famille. Seuls les coûts changent.
- **Ordre** : la première est la référence ; il en faut deux autres au moins. Chaque autre est au moins aussi
  défavorable sur tous les coûts, et plus défavorable sur un au moins. Une hypothèse plus favorable est refusée : la
  plus optimiste sert de référence, et cela se voit. L'heure des swaps ne se classe pas : elle ne change pas.
- **Même mesure** : données, stratégie, paramètres, fenêtre, taille, graine et code identiques, sinon refus.
- **Étiquette** : chaque coût affiché porte « déclaré, non mesuré ». Aucun n'est dit certain ni maximal
  (``COSTS_NOTE``). La source écrite avec un coût n'est pas recopiée : ce texte libre pourrait dire le contraire.
- **Aucune admission** : exploration seulement ; données ``SIMULATED``, ou barres de la voie à coûts déclarés. Un
  historique externe est refusé, car la porte 2 en admet la source.
- **Montants** : ceux de ``explore``. Retenus pour une hypothèse, ils le sont pour toutes, car elles partagent leurs
  trades.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import ClassVar, Final, Literal
from uuid import UUID

from traderia.lab.validation import TradingCalendar

from .errors import BacktestError, InstrumentParametersError
from .exploratory import EXPLORATORY_TITLE, NO_PROFITABILITY_PROOF, ExploratoryReport, explore
from .exploratory_file import exploratory_origins
from .gate2 import AMOUNTS_WITHHELD, SPREAD_NOTE, mentions_lines
from .instruments import (
    DECLARED_COST_MENTION,
    DECLARED_XM_COST_FIELDS,
    SWAP_FIELDS,
    SWAP_MODE_0_REFERENCE,
    InstrumentParameters,
    assumes_swap_unit,
    declared,
    declared_cost_issues,
)
from .launch import COST_NAMES
from .runner import (
    DECLARED_COSTS_MENTIONS,
    BacktestReport,
    BacktestRequest,
    costs_are_registered,
    execution_conditions,
    request_with_instruments,
)

COSTS_NOTE: Final = (
    "Aucun de ces coûts n'est mesuré, certain ni maximal : les coûts réels peuvent dépasser toutes ces hypothèses."
)
MIN_HYPOTHESES: Final = 3
"""La référence et deux hypothèses plus défavorables au moins (décision du propriétaire, 2026-12-23)."""
LIQUIDITY: Final = "liquidity_lots_per_fill"
DECLARABLE: Final = (*DECLARED_XM_COST_FIELDS, LIQUIDITY)
_LOWER_IS_HARDER: Final = frozenset({"swap_long_points", "swap_short_points", LIQUIDITY})
_UNRANKED: Final = "rollover_utc_minute"
_OWN_FIELDS: Final = {
    "experiment_id",
    "registered_at",
    "title",
    "hypothesis",
    "parent_experiment_id",
    "cost_assumptions",
    "spec_sha256",
}
"""Champs propres à chaque expérience ; tous les autres sont ceux de la référence."""


class CostHypothesesError(BacktestError):
    """Hypothèses de coûts qui ne se comparent pas."""


def with_declared_costs(
    parameters: InstrumentParameters, changes: Mapping[str, Decimal], *, version: str, source: str
) -> InstrumentParameters:
    """Les mêmes caractéristiques avec d'autres coûts, chacun étiqueté « déclaré, non mesuré : source ». Tous les coûts
    du résultat sont contrôlés (``declared_cost_issues``) : ni nul, ni crédit, ni sans source. Un débit de nuit n'est
    jamais plus favorable que celui de départ : le plancher lu au terminal ne se contourne pas ici."""
    if unknown := sorted(set(changes) - set(DECLARABLE)):
        raise CostHypothesesError(f"une hypothèse ne change que des coûts, jamais {', '.join(unknown)}")
    if version == parameters.version:
        raise CostHypothesesError(f"version {version} déjà donnée à d'autres coûts")
    current = parameters.sourced()
    costs = {
        name: declared(
            value,
            f"{SWAP_MODE_0_REFERENCE} {source}"
            if name in SWAP_FIELDS and assumes_swap_unit(current[name])
            else f"{DECLARED_COST_MENTION} : {source}",
        )
        for name, value in changes.items()
    }
    values = {**dict(parameters), **costs, "version": version}
    found = InstrumentParameters.model_validate(values)
    if issues := declared_cost_issues(found):
        raise InstrumentParametersError("hypothèse de coûts : " + " ; ".join(issues))
    if softer := [name for name in SWAP_FIELDS if name in changes and changes[name] > current[name].value]:
        raise CostHypothesesError(f"débit de nuit plus favorable que celui de départ : {', '.join(softer)}")
    return found


def hypothesis_request(
    reference: BacktestRequest,
    parameters: InstrumentParameters,
    *,
    experiment_id: UUID,
    registered_at: datetime,
    title: str,
) -> BacktestRequest:
    """La demande de ``reference`` avec d'autres coûts : une expérience neuve, à enregistrer avant de la lancer."""
    changes = {
        "experiment_id": experiment_id,
        "registered_at": registered_at,
        "title": title,
        "parent_experiment_id": reference.spec.experiment_id,
    }
    return request_with_instruments(reference, {parameters.symbol: parameters}, spec_changes=changes)


@dataclass(frozen=True, slots=True)
class CostHypothesis:
    parameters: InstrumentParameters
    measures: ExploratoryReport

    def costs_line(self) -> str:
        """Chaque coût avec son étiquette ; une liquidité absente est l'hypothèse du moteur."""
        found = self.parameters.sourced()
        shown = [
            f"{COST_NAMES[name]} {format(found[name].value, 'f')} ({DECLARED_COST_MENTION})"
            for name in DECLARABLE
            if name in found
        ]
        if LIQUIDITY not in found:
            shown.append(f"{COST_NAMES[LIQUIDITY]} illimitée, hypothèse du moteur")
        return f"Coûts {self.parameters.symbol} : {' ; '.join(shown)}."

    def amounts_line(self) -> str:
        found = self.measures
        mean_r = "—" if found.mean_r is None else f"{found.mean_r:.3f}"
        by_period = " ; ".join(format(net, "f") for net in found.subperiod_net)
        return (
            f"Gain net après coûts : {format(found.net_realistic, 'f')} ; spreads × {found.spread_multiplier} : "
            f"{format(found.net_spread_stress, 'f')} ; par tiers : {by_period} ; R moyen : {mean_r}."
        )


@dataclass(frozen=True, slots=True)
class CostHypothesesReport:
    """Mesures de chaque hypothèse, la référence d'abord ; aucune méthode ne juge ni ne change un statut."""

    hypotheses: tuple[CostHypothesis, ...]
    admissibility: ClassVar[Literal["NOT_ADMISSIBLE"]] = "NOT_ADMISSIBLE"

    def text(self) -> str:
        withheld = any(item.measures.amounts_withheld for item in self.hypotheses)
        first = self.hypotheses[0].measures
        lines = [
            first.origin_line,
            EXPLORATORY_TITLE,
            NO_PROFITABILITY_PROOF,
            *mentions_lines(first.mentions or DECLARED_COSTS_MENTIONS),
            COSTS_NOTE,
            f"{len(self.hypotheses)} hypothèses de coûts sur les mêmes données et la même stratégie, du "
            f"{first.start.isoformat()} au {first.end.isoformat()}, {first.trading_days} jours de trading.",
        ]
        for number, item in enumerate(self.hypotheses, start=1):
            kind = "référence" if number == 1 else "plus défavorable que la référence"
            lines += [
                f"Hypothèse {number}, {kind} : {item.measures.n_trades} trades ; expérience "
                f"{item.measures.experiment_id}, résultat {item.measures.result_id}.",
                item.costs_line(),
                *([] if withheld else [item.amounts_line()]),
            ]
        lines += [
            AMOUNTS_WITHHELD if withheld else self._lowest_line(),
            SPREAD_NOTE + ".",
            "Aucune admission : ce rapport ne décide rien, quelle que soit l'hypothèse.",
        ]
        return "\n".join(lines)

    def _lowest_line(self) -> str:
        nets = [
            (net, number, spreads)
            for number, item in enumerate(self.hypotheses, start=1)
            for net, spreads in (
                (item.measures.net_realistic, "coûts de l'hypothèse"),
                (item.measures.net_spread_stress, f"spreads × {item.measures.spread_multiplier}"),
            )
        ]
        net, number, spreads = min(nets, key=lambda found: found[0])
        return f"Gain net le plus bas de ce rapport : {format(net, 'f')} (hypothèse {number}, {spreads})."


def _parameters(request: BacktestRequest) -> InstrumentParameters:
    if len(request.instruments) != 1:
        raise CostHypothesesError("un seul instrument par rapport")
    (parameters,) = request.instruments.values()
    return parameters


def _check_request(request: BacktestRequest) -> None:
    if (request.phase, request.spec.purpose) != ("EXPLORATION", "EXPLORATORY"):
        raise CostHypothesesError("hypothèses de coûts : exploration seulement")
    parameters = _parameters(request)
    if not costs_are_registered(request):
        raise CostHypothesesError("coûts différents de ceux de l'expérience enregistrée")
    if issues := declared_cost_issues(parameters):
        raise CostHypothesesError("hypothèse de coûts : " + " ; ".join(issues))


def _conditions(request: BacktestRequest) -> tuple[object, ...]:
    """Tout ce qui doit rester identique d'une hypothèse à l'autre."""
    parameters = _parameters(request)
    return (
        request.spec.model_dump(exclude=_OWN_FIELDS),
        parameters.model_dump(exclude={"version", "notes", *DECLARABLE}),
        [assumes_swap_unit(parameters.sourced()[name]) for name in SWAP_FIELDS],
        execution_conditions(request),
    )


def _amounts(request: BacktestRequest) -> dict[str, Decimal | None]:
    found = _parameters(request).sourced()
    return {name: found[name].value if name in found else None for name in DECLARABLE}


def _softer(name: str, reference: Decimal | None, other: Decimal | None) -> bool:
    """Vrai si ``other`` est plus favorable ; une liquidité absente est illimitée, donc la plus favorable."""
    if name == _UNRANKED:
        return other != reference
    if reference is None or other is None:
        return other is None and reference is not None
    return other > reference if name in _LOWER_IS_HARDER else other < reference


def _check_costs(requests: Sequence[BacktestRequest]) -> None:
    amounts = [_amounts(request) for request in requests]
    if any(found in amounts[:i] for i, found in enumerate(amounts)):
        raise CostHypothesesError("deux hypothèses aux mêmes coûts")
    for found in amounts[1:]:
        if softer := [name for name in DECLARABLE if _softer(name, amounts[0][name], found[name])]:
            raise CostHypothesesError(f"plus favorable que la référence : {', '.join(softer)}")


def _check_report(request: BacktestRequest, report: BacktestReport) -> tuple[str, str]:
    """Contrôle le résultat d'une hypothèse et rend le code et l'environnement qui l'ont produit."""
    result, code = report.result, report.result.reproducibility
    if result.status != "COMPLETED" or code is None:
        raise CostHypothesesError(f"résultat {result.status} : seul un résultat complet se compare")
    if result.experiment_id != request.spec.experiment_id or code.spec_sha256 != request.spec.spec_sha256:
        raise CostHypothesesError("la demande n'est pas celle qui a produit ce résultat")
    if exploratory_origins(request, result) is None:
        raise CostHypothesesError("données SIMULATED seulement, ou barres XM_DEMO à coûts déclarés")
    if code.code_dirty:
        raise CostHypothesesError("code modifié depuis son commit")
    return code.code_ref, code.environment_sha256


def compare_cost_hypotheses(
    cases: Sequence[tuple[BacktestRequest, BacktestReport]], calendar: TradingCalendar
) -> CostHypothesesReport:
    """Rapport des hypothèses de ``cases``, la référence d'abord : chaque demande avec le rapport qu'elle a produit."""
    requests = [request for request, _ in cases]
    for request in requests:
        _check_request(request)
    if any(_conditions(request) != _conditions(requests[0]) for request in requests[1:]):
        raise CostHypothesesError("autre chose que les coûts change d'une hypothèse à l'autre")
    _check_costs(requests)
    if len(cases) < MIN_HYPOTHESES:
        raise CostHypothesesError(f"{MIN_HYPOTHESES} hypothèses au moins : la référence et deux plus défavorables")
    if len({_check_report(request, report) for request, report in cases}) != 1:
        raise CostHypothesesError("hypothèses produites par un autre code ou un autre environnement")
    return CostHypothesesReport(
        tuple(CostHypothesis(_parameters(request), explore(report, calendar)) for request, report in cases)
    )


__all__ = [
    "COSTS_NOTE",
    "CostHypothesesError",
    "CostHypothesesReport",
    "CostHypothesis",
    "compare_cost_hypotheses",
    "hypothesis_request",
    "with_declared_costs",
]
