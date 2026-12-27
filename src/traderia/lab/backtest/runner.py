"""Exécution d'une expérience de backtest préenregistrée, liée au registre du jalon 2.2.

Ordre imposé : vérifications de la demande (spécification préenregistrée, paramètres d'instrument compris dans son
empreinte, provenances) ; exécution consignée ; exposition des données consignée **avant** toute lecture ; lecture de
la seule fenêtre permise ; simulations brute, réaliste et majorées ; résultat consigné, quel qu'il soit (une
exposition refusée ou une interruption donnent un résultat ``ABORTED``, puis l'erreur remonte : aucune exécution ne
reste ouverte).

Fenêtre lue : exploration ``[split.start, split.validation_end)`` ; confirmation, le seul segment scellé
``[split.validation_end, split.end)``, dont l'exposition ``CONFIRMATION`` est consignée avant la lecture (règles du
registre : un segment ouvert ne sert plus à aucune confirmation). Aucun préchauffage sur des données antérieures en
confirmation : la stratégie attend d'avoir assez de barres (le walk-forward relève du jalon 2.4).

Le résultat distingue la provenance des données de marché (``data_origins``, celle des seuls jeux de données) et la
nature simulée de l'exécution (``metrics["execution_kind"] = "SIMULATED_BACKTEST"``) ; un backtest n'est jamais une
qualification prospective (ADR 0034 § 4 précisée). Les indicateurs sont descriptifs : ``decision`` reste
``INCONCLUSIVE`` jusqu'à la validation statistique du jalon 2.4.

Cette interface est celle que l'agent de recherche appellera (jalons 2.4 à 2.6) : une demande entièrement décrite par
des données (``BacktestRequest``), un registre injecté, aucun effet hors du registre et du répertoire des journaux.
"""

from __future__ import annotations

import traceback
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Final, Literal, Protocol
from uuid import UUID

from pydantic import JsonValue

from traderia.core.contracts import Bar, DataOrigin
from traderia.core.contracts.lab import (
    CostScenarioResult,
    DataQualityReport,
    ExperimentResult,
    ExperimentSpec,
    ReproducibilityRecord,
    SealedSegment,
)
from traderia.core.ids import uuid7
from traderia.core.ports import Clock
from traderia.lab.data import DatasetCatalog, open_defects
from traderia.lab.registry import (
    DataExposure,
    InstrumentRef,
    ResearchRun,
    confirms_on_market_data,
    gate2_record,
    spec_digest,
)
from traderia.lab.registry.canonical import unsigned_sha256
from traderia.lab.registry.reproducibility import reproducibility_record
from traderia.lab.registry.server_day import (
    DEFAULT_ENGINE_VERSION,
    TARGET_RULE_ADOPTED_AT,
    TICK_RULES_ENGINE_VERSION,
    UTC_MIDNIGHT,
    ServerDay,
    registered_server_day,
    required_engine_version,
    server_day_metrics,
)
from traderia.lab.validation import TradingCalendar
from traderia.lab.validation.config import BoundThresholds
from traderia.lab.validation.errors import ValidationRuleError
from traderia.lab.validation.primary import primary_test_outcome

from .costs import RunScenario, scenarios
from .engine import BacktestEngine, SizingPolicy, TargetRule
from .errors import SEALED_SEGMENT_CLOSED, BacktestError
from .feed import build_series, load_dataset_bars
from .gate2_measure import gate2_metrics
from .instruments import (
    EXECUTION_ONLY_FIELDS,
    SWAP_FIELDS,
    SWAP_MODE_0_NOTE,
    InstrumentParameters,
    MeasuredXmCosts,
    NoXmMeasurement,
    Sourced,
    assumes_swap_unit,
    check_parameters_for_origin,
    check_rollover_minutes,
    cost_assumptions_text,
    declared_values,
    execution_costs_status,
    is_xm_history,
)
from .metrics import r_values, summarize, trade_count, write_journal
from .records import RunOutcome
from .strategy import StrategyFactory

ENGINE_VERSION: Final = DEFAULT_ENGINE_VERSION
EXECUTION_KIND: Final = "SIMULATED_BACKTEST"
HYPOTHESES: Final = ("H-BT-01", "H-BT-02", "H-BT-03", "H-BT-04", "H-BT-05", "H-BT-06", "H-BT-07")
"""Hypothèses nommées du moteur (``docs/lab/backtest.md``), rappelées dans chaque résultat."""
TICK_RULES_HYPOTHESES: Final = ("H-XM-LIMIT-TICK", "H-XM-TARGET-TICK")
Phase = Literal["EXPLORATION", "CONFIRMATION"]
ExecutionPrudence = Literal["VERIFIED", "UNVERIFIED", "NOT_APPLICABLE"]


class ExperimentRecorder(Protocol):
    """Ce que le moteur demande au registre ; ``PgLabRegistry`` le fournit."""

    def closure(self, keys: Iterable[str]) -> tuple[tuple[str, ...], tuple[InstrumentRef, ...]]: ...

    def start_run(self, run: ResearchRun) -> None: ...

    def record_exposure(self, exposure: DataExposure) -> None: ...

    def record_session_exposures(self, exposures: Sequence[DataExposure]) -> None: ...

    def record_result(self, result: ExperimentResult, run_id: UUID | None) -> None: ...


@dataclass(frozen=True, slots=True)
class BacktestRequest:
    """Demande complète, décrite par des données : ce qu'un agent de recherche pourra composer seul."""

    spec: ExperimentSpec
    strategy_factory: StrategyFactory
    strategy_config: Mapping[str, JsonValue]
    instruments: Mapping[str, InstrumentParameters]
    execution_timeframe: Literal["M1", "M5", "M15", "H1", "D1"]
    sizing: SizingPolicy = field(default_factory=SizingPolicy)
    phase: Phase = "EXPLORATION"
    xm_measurements: Mapping[str, MeasuredXmCosts] = field(default_factory=dict)
    """Dernière mesure XM_DEMO des coûts par symbole : une hypothèse d'exécution déclarée plus favorable est refusée
    (H-BT-07 : l'appelant la fournit tant que le laboratoire n'a pas de lecteur des mesures du chantier 1)."""
    xm_measurement_absences: Mapping[str, NoXmMeasurement] = field(default_factory=dict)
    """Déclaration explicite et vérifiable qu'aucune mesure n'existe ; sur historique XM avec une valeur d'exécution
    déclarée, l'une des deux est exigée (le silence est refusé) et le résultat est alors ``UNVERIFIED``."""
    declared_xm_costs: bool = False
    """Voie exploratoire sur barres XM à coûts tous déclarés, jamais mesurés : demandée ici, jamais déduite. Exploration
    seulement ; le résultat est ``UNVERIFIED``, non admissible, et le dit (``declared_costs_record``)."""
    server_day: ServerDay = UTC_MIDNIGHT
    """Début des journées ``D1`` agrégées, préenregistré ; jamais un paramètre de stratégie ni de variante."""
    session_id: UUID | None = None
    """Séance du segment scellé (``sealed.py``) : les confirmations d'une même séance sont exposées ensemble
    (``DataExposure.batch_id``). Attribuée par la séance seule ; jamais hors d'une confirmation."""


@dataclass(frozen=True, slots=True)
class BacktestReport:
    result: ExperimentResult
    run: ResearchRun
    exposure: DataExposure
    outcomes: Mapping[RunScenario, RunOutcome]


def read_window(spec: ExperimentSpec, phase: Phase) -> tuple[datetime, datetime]:
    if spec.split is None:
        raise BacktestError("un backtest de stratégie préenregistre sa séparation chronologique")
    if phase == "CONFIRMATION":
        return spec.split.validation_end, spec.split.end
    return spec.split.start, spec.split.validation_end


def target_rule_for(registered_at: datetime) -> TargetRule:
    """Règle des objectifs en vigueur au préenregistrement. Ni l'appelant ni l'horloge de l'exécution ne la
    choisissent : la règle la plus favorable n'est jamais une option, et une expérience plus ancienne se rejoue sans
    changement."""
    return "TOUCH" if registered_at < TARGET_RULE_ADOPTED_AT else "ONE_TICK_THROUGH"


def engine_version(request: BacktestRequest) -> str:
    """La version que le registre exige du résultat (``engine_version_refusals``) : une seule définition."""
    return required_engine_version(request.spec.registered_at, default_day=request.server_day.is_default)


def _check_phase(request: BacktestRequest) -> None:
    if request.session_id is not None and request.phase != "CONFIRMATION":
        raise BacktestError("une séance du segment scellé ne réunit que des confirmations")
    if (request.spec.purpose == "CONFIRMATORY") != (request.phase == "CONFIRMATION"):
        raise BacktestError("une confirmation lit son seul segment scellé ; une exploration ne le lit jamais")
    if request.declared_xm_costs and request.spec.purpose != "EXPLORATORY":
        raise BacktestError("voie à coûts déclarés : exploration seulement")


def check_request(request: BacktestRequest) -> None:
    """Refuse toute demande qui contournerait le préenregistrement, les provenances ou les phases."""
    spec = request.spec
    if spec.kind != "STRATEGY_BACKTEST" or spec.purpose == "PROSPECTIVE":
        raise BacktestError("le moteur exécute des backtests ; jamais une qualification prospective")
    if spec.spec_sha256 is None or spec.spec_sha256 != spec_digest(spec):
        raise BacktestError("spécification non préenregistrée ou modifiée depuis son enregistrement")
    if spec.cost_stress is None:
        raise BacktestError("scénarios de coûts majorés absents de la spécification")
    _check_server_day(request)
    if not costs_are_registered(request):
        raise BacktestError("paramètres d'instrument différents de ceux de la spécification (cost_assumptions)")
    check_rollover_minutes(request.instruments.values(), request.server_day, spec.registered_at)
    _check_phase(request)
    ref = request.strategy_factory(spec.seed).ref
    if (ref.strategy_id, ref.strategy_version) != (spec.strategy_id, spec.strategy_version):
        raise BacktestError("la stratégie exécutée n'est pas celle de la spécification")
    symbols = {symbol for ref_ in spec.datasets for symbol in ref_.symbols}
    for symbol, parameters in request.instruments.items():
        if parameters.symbol != symbol:
            raise BacktestError(f"paramètres de {parameters.symbol} donnés pour {symbol}")
        sources = [ref_ for ref_ in spec.datasets if symbol in ref_.symbols]
        if not sources:
            raise BacktestError(f"{symbol} absent des jeux de données de la spécification")
        for source in sources:
            if parameters.price_source != source.price_source:
                raise BacktestError(f"{symbol} : paramètres établis pour une autre source de prix")
            check_parameters_for_origin(
                parameters,
                source.data_origin,
                measured=request.xm_measurements.get(symbol),
                declared_costs=request.declared_xm_costs,
            )
    if not set(request.instruments) <= symbols:
        raise BacktestError("instrument hors des jeux de données")
    _check_measurement_statements(request)


def _check_server_day(request: BacktestRequest) -> None:
    """Le jour exécuté est celui du préenregistrement, vaut pour les prix lus et s'accorde avec l'heure des swaps."""
    day, spec = request.server_day, request.spec
    if registered_server_day(spec.cost_assumptions) != day.label:
        raise BacktestError("jour du serveur différent de celui de la spécification (cost_assumptions)")
    if day.is_default:
        return
    if request.execution_timeframe == "D1":
        raise BacktestError("barres D1 déjà formées par la source : un jour du serveur ne s'y applique pas")
    if any(ref.price_source != day.price_source for ref in spec.datasets):
        raise BacktestError("jour du serveur établi pour une autre source de prix")
    day.start_of(read_window(spec, request.phase)[0])  # refuse une fenêtre antérieure au jour connu
    if day.basis == "XM_MEASURED" and (issues := rollover_disagreements(request)):
        raise BacktestError("heure des swaps contraire au jour du serveur mesuré : " + " ; ".join(issues))


def rollover_disagreements(request: BacktestRequest) -> list[str]:
    """Instruments dont le passage de jour des swaps (H-BT-04), à heure fixe, diffère d'un début de journée de la
    fenêtre lue. Une fenêtre qui contient un changement d'heure en a donc toujours au moins un."""
    minutes = request.server_day.minutes_between(*read_window(request.spec, request.phase))
    return [
        f"{symbol} : swap à {p.rollover_utc_minute.value}, journée à {minute} (minutes UTC)"
        for symbol, p in sorted(request.instruments.items())
        for minute in minutes
        if p.rollover_utc_minute.value != minute
    ]


def server_day_measured(request: BacktestRequest) -> bool:
    """Faux pour tout backtest sur un historique XM dont le jour du serveur n'est pas mesuré (H-CLK-03) : barres ``D1``
    et heure des swaps en dépendent, et le résultat reste exploratoire. Quelles que soient les barres lues ou les
    positions gardées : savoir si une position passe un début de journée inconnu est impossible."""
    if request.server_day.basis == "XM_MEASURED":
        return True
    return not any(
        symbol in ref.symbols and is_xm_history(p, ref.data_origin)
        for symbol, p in request.instruments.items()
        for ref in request.spec.datasets
    )


def server_day_record(request: BacktestRequest) -> dict[str, JsonValue]:
    """Clés que le jour du serveur ajoute aux indicateurs ; ``server_day_measured`` est toujours écrite, vraie ou
    fausse, pour qu'aucun résultat ne laisse le jour inconnu. Depuis ``1.3.0``, la version du moteur est aussi toujours
    écrite, pour un walk-forward ou une exécution interrompue."""
    record = server_day_metrics(request.server_day, rollover_disagreements(request))
    return {**record, **tick_rules_record(request), "server_day_measured": server_day_measured(request)}


def tick_rules_record(request: BacktestRequest) -> dict[str, JsonValue]:
    """Version ``1.3.0`` écrite dans tout résultat qu'elle produit, terminé, interrompu ou de walk-forward ; rien avant
    elle, pour que les anciens résultats restent identiques."""
    version = engine_version(request)
    return {"engine_version": version} if version == TICK_RULES_ENGINE_VERSION else {}


COSTS_BASIS_KEY: Final = gate2_record.COSTS_BASIS_KEY
DECLARED_COSTS_MENTIONS: Final = (
    "coûts déclarés, non mesurés",
    "exécution simulée, pas une mesure XM",
    "non admissible",
)
"""Mentions de tout résultat de la voie à coûts déclarés, dans cet ordre."""

SWAP_UNIT_KEY: Final = "swap_unit"
"""Écrite sous le mode de swap 0 seulement : l'unité des deux swaps est supposée."""


def _assumes_swap_unit(request: BacktestRequest) -> bool:
    return any(assumes_swap_unit(p.sourced()[name]) for p in request.instruments.values() for name in SWAP_FIELDS)


def declared_costs_record(request: BacktestRequest) -> dict[str, JsonValue]:
    """Clés de la voie à coûts déclarés, dans tout résultat, terminé, interrompu ou de walk-forward ; rien ailleurs,
    pour que les autres résultats restent identiques. La porte 2 lit ``COSTS_BASIS_KEY`` et ne peut alors être tenue."""
    if not request.declared_xm_costs:
        return {}
    return {
        COSTS_BASIS_KEY: "DECLARED_NOT_MEASURED",
        "admissibility": "NOT_ADMISSIBLE",
        "mentions": list[JsonValue](DECLARED_COSTS_MENTIONS),
        **({SWAP_UNIT_KEY: "ASSUMED_POINTS"} if _assumes_swap_unit(request) else {}),
    }


def declared_costs_text(request: BacktestRequest) -> str:
    """Phrase d'analyse de la voie à coûts déclarés ; vide ailleurs."""
    if not request.declared_xm_costs:
        return ""
    note = f" ; {SWAP_MODE_0_NOTE}" if _assumes_swap_unit(request) else ""
    return f"Exploration : {', '.join(DECLARED_COSTS_MENTIONS)} ; swap inconnu, débit de prudence{note}. "


def costs_are_registered(request: BacktestRequest) -> bool:
    """Vrai si les paramètres d'instrument de la demande sont ceux de l'expérience enregistrée."""
    return request.spec.cost_assumptions == cost_assumptions_text(request.instruments.values(), request.server_day)


def execution_conditions(request: BacktestRequest) -> tuple[object, ...]:
    """Ce qui décide d'une exécution, hors spécification et paramètres d'instrument."""
    return (
        request.strategy_factory(request.spec.seed).ref,
        dict(request.strategy_config),
        request.execution_timeframe,
        request.sizing,
        request.server_day,
        request.declared_xm_costs,
    )


def request_with_instruments(
    request: BacktestRequest, instruments: Mapping[str, InstrumentParameters], *, spec_changes: Mapping[str, object]
) -> BacktestRequest:
    """La même demande avec d'autres paramètres d'instrument : une spécification neuve, à enregistrer. Tout le reste,
    jour du serveur compris, vient de ``request``."""
    values = {
        **dict(request.spec),
        **spec_changes,
        "cost_assumptions": cost_assumptions_text(instruments.values(), request.server_day),
        "spec_sha256": None,
    }
    spec = ExperimentSpec.model_validate(values)
    check_rollover_minutes(instruments.values(), request.server_day, spec.registered_at)
    registered = spec.model_copy(update={"spec_sha256": spec_digest(spec)})
    return replace(request, spec=registered, instruments=instruments)


def data_defects(spec: ExperimentSpec, quality: Sequence[DataQualityReport]) -> dict[str, JsonValue]:
    """Défauts de données ouverts (``open_defects``), par jeu : le rapport et le nombre de constats. Un jeu
    ``SIMULATED``, qui ne conclut jamais sur un marché, n'en compte aucun. ``quality`` : un rapport par jeu cité, dans
    l'ordre."""
    defects: dict[str, JsonValue] = {}
    for ref, report in zip(spec.datasets, quality, strict=True):
        found = Counter(finding.check for finding in open_defects(report))
        if found and ref.data_origin is not DataOrigin.SIMULATED:
            defects[f"{ref.dataset_id}@{ref.version}"] = {
                "report_id": str(report.report_id),
                "checks": dict(sorted(found.items())),
            }
    return defects


def data_quality_record(spec: ExperimentSpec, quality: Sequence[DataQualityReport]) -> dict[str, JsonValue]:
    """Clés de la qualité des données d'un résultat complet : ``data_quality_resolved`` est toujours écrite, vraie ou
    fausse, pour qu'aucun résultat ne laisse la qualité inconnue ; ``data_defects`` s'y ajoute sur un défaut ouvert."""
    defects = data_defects(spec, quality)
    return {"data_quality_resolved": not defects, **({"data_defects": defects} if defects else {})}


def aborted_quality_record(spec: ExperimentSpec, quality: Sequence[DataQualityReport]) -> dict[str, JsonValue]:
    """Clés d'une exécution interrompue : jamais ``data_quality_resolved`` vraie, faute d'être allée au bout ; fausse,
    avec ``data_defects``, sur un défaut ouvert, sinon absente."""
    defects = data_defects(spec, quality)
    return {"data_quality_resolved": False, "data_defects": defects} if defects else {}


def _declares_on_xm(request: BacktestRequest, symbol: str) -> bool:
    """Vrai si ``symbol`` est backtesté sur un historique XM avec au moins une valeur d'exécution déclarée."""
    parameters = request.instruments[symbol]
    on_xm = any(is_xm_history(parameters, ref.data_origin) for ref in request.spec.datasets if symbol in ref.symbols)
    return on_xm and any(name in EXECUTION_ONLY_FIELDS for name in parameters.declared_fields())


def _check_measurement_statements(request: BacktestRequest) -> None:
    """H-BT-07 en échec fermé : mesure fournie ou absence déclarée, jamais le silence ni les deux à la fois."""
    for symbol, absence in request.xm_measurement_absences.items():
        if absence.symbol != symbol:
            raise BacktestError(f"déclaration d'absence de mesure de {absence.symbol} donnée pour {symbol}")
        if symbol in request.xm_measurements:
            raise BacktestError(f"{symbol} : mesure XM fournie et absence de mesure déclarée, contradictoires")
    for symbol, measured in request.xm_measurements.items():
        if measured.symbol != symbol:
            raise BacktestError(f"mesure XM de {measured.symbol} donnée pour {symbol}")
    for symbol in request.instruments:
        if not _declares_on_xm(request, symbol):
            continue
        if symbol not in request.xm_measurements and symbol not in request.xm_measurement_absences:
            raise BacktestError(
                f"{symbol} : valeur d'exécution déclarée sur historique XM sans la dernière mesure XM ni la "
                "déclaration vérifiable de son absence (le silence ne vaut pas absence de mesure)"
            )


def execution_prudence(request: BacktestRequest) -> ExecutionPrudence:
    """``VERIFIED`` : toute valeur d'exécution déclarée sur historique XM a été jugée contre une mesure ;
    ``UNVERIFIED`` : au moins une ne l'a pas été (absence de mesure déclarée), résultat exploratoire ;
    ``NOT_APPLICABLE`` : aucune valeur d'exécution déclarée sur historique XM."""
    symbols = [symbol for symbol in request.instruments if _declares_on_xm(request, symbol)]
    if not symbols:
        return "NOT_APPLICABLE"
    if any(symbol not in request.xm_measurements for symbol in symbols):
        return "UNVERIFIED"
    return "VERIFIED"


def _measurement_references(request: BacktestRequest) -> dict[str, JsonValue]:
    """Références des mesures XM qui ont servi à juger la prudence des hypothèses d'exécution."""
    references: dict[str, JsonValue] = {}
    for symbol, measured in sorted(request.xm_measurements.items()):
        found = [getattr(measured, name) for name in type(measured).model_fields]
        references[symbol] = list[JsonValue](sorted({item.reference for item in found if isinstance(item, Sourced)}))
    return references


ENGINE_ASSUMPTIONS: Final[dict[str, JsonValue]] = {
    "fill_prices": "ENGINE_ASSUMPTION H-BT-01 H-BT-05 : prix des barres, ordre des prix dans la barre défavorable",
    "gap_fills": "ENGINE_ASSUMPTION H-BT-05 : exécution à l'ouverture au-delà du niveau, plus le glissement",
    "data_gaps": "ENGINE_ASSUMPTION : rien ne s'exécute dans un trou ; exécution à la première barre suivante",
    "partial_fills": "ENGINE_ASSUMPTION : volume plafonné par liquidity_lots_per_fill, reste annulé",
}


def execution_basis(request: BacktestRequest) -> dict[str, JsonValue]:
    """D'où vient chaque aspect de l'exécution simulée : hypothèse du moteur, hypothèse déclarée, caractéristique XM
    (spécification de symbole ou coûts mesurés). Aucune exécution d'un backtest n'est une exécution observée chez XM
    (``xm_observed_fills`` vaut toujours 0) ; une liquidité absente est une hypothèse de liquidité illimitée."""
    per_symbol: dict[str, JsonValue] = {
        symbol: {
            "slippage_points": p.slippage_points.basis,
            "liquidity_lots_per_fill": (
                "UNBOUNDED_ASSUMPTION" if p.liquidity_lots_per_fill is None else p.liquidity_lots_per_fill.basis
            ),
            "spread_floor_points": p.spread_floor_points.basis,
            "contract": p.point.basis,
        }
        for symbol, p in sorted(request.instruments.items())
    }
    return {**ENGINE_ASSUMPTIONS, "xm_observed_fills": 0, "per_symbol": per_symbol}


def _analysis(spec: ExperimentSpec, request: BacktestRequest, opened: OpenedRun, extra: str) -> str:
    declared = sorted({name for p in request.instruments.values() for name in p.declared_fields()})
    origins = ", ".join(origin.value for origin in spec.data_origins)
    text = declared_costs_text(request) + (
        f"Backtest à exécution simulée ({EXECUTION_KIND}) sur données de marché {origins} : mesure du passé, jamais "
        "une qualification prospective ni une mesure XM de l'exécution. Indicateurs descriptifs ; validation "
        "statistique au jalon 2.4. "
    )
    if execution_prudence(request) == "UNVERIFIED":
        text += (
            "Prudence des coûts d'exécution non vérifiée (aucune mesure XM) : résultat exploratoire, aucune "
            "conclusion MARKET avant un recalcul avec une mesure. "
        )
    if not server_day_measured(request):
        text += (
            "Historique XM dont le jour du serveur n'est pas mesuré (barres journalières, heure des swaps) : résultat "
            "exploratoire, aucune conclusion MARKET. "
        )
    if data_defects(spec, opened.quality):
        text += (
            "Un défaut de données que rien n'explique reste ouvert dans le rapport de qualité : résultat exploratoire, "
            "aucune conclusion MARKET. "
        )
    if declared:
        status = execution_costs_status(request.instruments.values())
        text += f"Coûts {status} ; hypothèses déclarées (jamais des observations du courtier) : {', '.join(declared)}. "
    return (text + extra)[:4000]


def run_config(request: BacktestRequest, start: datetime, end: datetime) -> dict[str, JsonValue]:
    """Configuration de l'exécution, comprise dans l'empreinte de reproductibilité."""
    day = request.server_day
    extra: dict[str, JsonValue] = {} if day.is_default else {"server_day": day.label}
    if request.declared_xm_costs:
        extra["declared_xm_costs"] = True
    return {
        **extra,
        "engine_version": engine_version(request),
        "phase": request.phase,
        "window": [start.isoformat(), end.isoformat()],
        "execution_timeframe": request.execution_timeframe,
        "strategy": dict(request.strategy_config),
        "instruments": {symbol: p.sha256() for symbol, p in sorted(request.instruments.items())},
        "sizing": dict(request.sizing.as_config()),
        "xm_measurements": {symbol: unsigned_sha256(m) for symbol, m in sorted(request.xm_measurements.items())},
        "xm_measurement_absences": {
            symbol: unsigned_sha256(a) for symbol, a in sorted(request.xm_measurement_absences.items())
        },
    }


@dataclass(frozen=True, slots=True)
class OpenedRun:
    reproducibility: ReproducibilityRecord
    run: ResearchRun
    datasets: tuple[str, ...]
    instruments: tuple[InstrumentRef, ...]
    quality: tuple[DataQualityReport, ...]  # un rapport accepté par jeu cité, dans l'ordre de la spécification


def _accepted_quality(
    request: BacktestRequest, *, catalog: DatasetCatalog, clock: Clock
) -> tuple[DataQualityReport, ...]:
    """Vérifie la demande, puis la preuve de qualité de chaque jeu cité ; rien n'est consigné."""
    check_request(request)
    if any(a.consulted_at > clock.now() for a in request.xm_measurement_absences.values()):
        raise BacktestError("absence de mesure déclarée après l'instant de l'exécution")
    return tuple(catalog.require_quality(ref) for ref in request.spec.datasets)


def open_run(
    request: BacktestRequest,
    *,
    recorder: ExperimentRecorder,
    catalog: DatasetCatalog,
    clock: Clock,
    repository: Path,
    config: Mapping[str, JsonValue],
) -> OpenedRun:
    """Vérifie la demande et la preuve de qualité de chaque jeu cité, consigne l'exécution et résout la fermeture des
    jeux et des instruments ; aucune barre n'est lue. Une confirmation sur des données de marché est refusée avant tout
    enregistrement, avec ou sans ``session_id`` (``SEALED_SEGMENT_CLOSED``)."""
    quality = _accepted_quality(request, catalog=catalog, clock=clock)
    if confirms_on_market_data(request.spec):
        raise BacktestError(SEALED_SEGMENT_CLOSED)
    return _record_run(request, quality, recorder=recorder, clock=clock, repository=repository, config=config)


def _record_run(
    request: BacktestRequest,
    quality: tuple[DataQualityReport, ...],
    *,
    recorder: ExperimentRecorder,
    clock: Clock,
    repository: Path,
    config: Mapping[str, JsonValue],
) -> OpenedRun:
    spec = request.spec
    reproducibility = reproducibility_record(
        spec, repository=repository, config=dict(config), dataset_sha256s=[ref.content_sha256 for ref in spec.datasets]
    )
    run = ResearchRun(
        run_id=uuid7(),
        experiment_id=spec.experiment_id,
        claim=spec.claim,
        started_at=clock.now(),
        started_by=spec.registered_by,
        code_ref=reproducibility.code_ref,
        code_dirty=reproducibility.code_dirty,
        environment_sha256=reproducibility.environment_sha256,
    )
    recorder.start_run(run)
    datasets, refs = recorder.closure(f"{ref.dataset_id}@{ref.version}" for ref in spec.datasets)
    return OpenedRun(reproducibility=reproducibility, run=run, datasets=datasets, instruments=refs, quality=quality)


@dataclass(frozen=True, slots=True)
class PreparedRun:
    """Exécution ouverte et exposition prête, non consignée : rien n'est encore lu."""

    request: BacktestRequest
    opened: OpenedRun
    exposure: DataExposure
    start: datetime
    end: datetime


def prepare_backtest(
    request: BacktestRequest, *, recorder: ExperimentRecorder, catalog: DatasetCatalog, clock: Clock, repository: Path
) -> PreparedRun:
    """Vérifie la demande, ouvre l'exécution et prépare son exposition, sans la consigner ni rien lire. Une confirmation
    sur des données de marché est refusée (``open_run``)."""
    check_request(request)
    config = run_config(request, *read_window(request.spec, request.phase))
    opened = open_run(request, recorder=recorder, catalog=catalog, clock=clock, repository=repository, config=config)
    return _with_exposure(request, opened, clock)


def _prepare_sealed(
    request: BacktestRequest, *, recorder: ExperimentRecorder, catalog: DatasetCatalog, clock: Clock, repository: Path
) -> PreparedRun:
    """Même préparation pour une finaliste du circuit interne de ``sealed.py``, seul appelant (liste fermée) : la seule
    ouverture d'une confirmation sur des données de marché."""
    quality = _accepted_quality(request, catalog=catalog, clock=clock)
    config = run_config(request, *read_window(request.spec, request.phase))
    opened = _record_run(request, quality, recorder=recorder, clock=clock, repository=repository, config=config)
    return _with_exposure(request, opened, clock)


def _with_exposure(request: BacktestRequest, opened: OpenedRun, clock: Clock) -> PreparedRun:
    spec = request.spec
    start, end = read_window(spec, request.phase)
    exposure = DataExposure(
        exposure_id=uuid7(),
        exposed_at=clock.now(),
        role=request.phase,
        scope="PRICES",
        claim=spec.claim,
        experiment_id=spec.experiment_id,
        run_id=opened.run.run_id,
        batch_id=request.session_id,
        datasets=opened.datasets,
        instruments=opened.instruments,
        start=start,
        end=end,
        data_origins=spec.data_origins,
    )
    return PreparedRun(request=request, opened=opened, exposure=exposure, start=start, end=end)


def abort_prepared(prepared: PreparedRun, *, recorder: ExperimentRecorder, clock: Clock, error: BaseException) -> None:
    """Exposition refusée : rien n'est lu, l'exécution est close par un résultat interrompu."""
    result = aborted_result(prepared.request, prepared.opened, None, clock, error)
    recorder.record_result(result, prepared.opened.run.run_id)


def run_prepared(
    prepared: PreparedRun,
    *,
    recorder: ExperimentRecorder,
    catalog: DatasetCatalog,
    clock: Clock,
    journal_root: Path,
    bound: BoundThresholds | None = None,
) -> BacktestReport:
    """Lit et simule une exécution préparée dont l'exposition est **déjà consignée**, puis consigne son résultat."""
    request, start, end = prepared.request, prepared.start, prepared.end
    opened, run = prepared.opened, prepared.opened.run
    holdout = request.spec.sealed_segment() if request.phase == "CONFIRMATION" else None  # ouvert dès l'exposition
    try:
        outcomes, artifacts, calendar = _simulate(
            request, catalog=catalog, clock=clock, start=start, end=end, journal_root=journal_root, run_id=run.run_id
        )
        result = _result(
            request,
            outcomes=outcomes,
            artifacts=artifacts,
            opened=opened,
            holdout=holdout,
            clock=clock,
            start=start,
            end=end,
            bound=bound,
            calendar=calendar,
        )
    # Ctrl-C et sortie du programme compris : une exécution restée ouverte bloquerait tout nouvel essai.
    except (Exception, KeyboardInterrupt, SystemExit) as error:
        recorder.record_result(aborted_result(request, opened, holdout, clock, error), run.run_id)
        raise
    recorder.record_result(result, run.run_id)
    return BacktestReport(result=result, run=run, exposure=prepared.exposure, outcomes=outcomes)


def run_backtest_experiment(
    request: BacktestRequest,
    *,
    recorder: ExperimentRecorder,
    catalog: DatasetCatalog,
    clock: Clock,
    repository: Path,
    journal_root: Path,
    bound: BoundThresholds | None = None,
) -> BacktestReport:
    """``bound`` : seuils de validation en vigueur à l'enregistrement (``ValidationConfig.for_registration``), pour
    le test principal ; absents, un test qui en dépend (bootstrap) est refusé et ``p_value`` reste vide. Une
    confirmation sur des données de marché est refusée avant tout enregistrement, avec ou sans
    ``session_id`` (``SEALED_SEGMENT_CLOSED``)."""
    prepared = prepare_backtest(request, recorder=recorder, catalog=catalog, clock=clock, repository=repository)
    try:
        recorder.record_exposure(prepared.exposure)  # avant toute lecture
    except (Exception, KeyboardInterrupt, SystemExit) as error:  # même raison que dans ``run_prepared``
        abort_prepared(prepared, recorder=recorder, clock=clock, error=error)
        raise
    return run_prepared(
        prepared, recorder=recorder, catalog=catalog, clock=clock, journal_root=journal_root, bound=bound
    )


def error_without_text(error: BaseException) -> str:
    """Type de l'erreur et dernière fonction de ``traderia`` traversée, jamais son texte : il peut citer un prix, et un
    résultat se garde et s'affiche. Aucun numéro de ligne : un rejeu après une retouche du code donnerait un autre
    résultat."""
    place = "hors de traderia"
    for frame, _ in traceback.walk_tb(error.__traceback__):
        module = str(frame.f_globals.get("__name__", ""))
        if module.startswith("traderia."):
            place = f"{module}, {frame.f_code.co_qualname}"
    return f"{type(error).__name__} ({place})"


def aborted_result(
    request: BacktestRequest,
    opened: OpenedRun,
    holdout: SealedSegment | None,
    clock: Clock,
    error: BaseException,
) -> ExperimentResult:
    """Résultat d'une exécution interrompue : conservé, jamais concluant, sans le texte de l'erreur, qui remonte ensuite
    entière à l'appelant. L'exposition consignée reste comptée : les données ont pu être lues."""
    spec = request.spec
    return ExperimentResult(
        result_id=uuid7(),
        experiment_id=spec.experiment_id,
        completed_at=clock.now(),
        status="ABORTED",
        decision="INCONCLUSIVE",
        claim=spec.claim,
        n_observations=0,
        n_unit="TRADES",
        metrics={
            "execution_kind": EXECUTION_KIND,
            "error": type(error).__name__,
            **server_day_metrics(request.server_day, rollover_disagreements(request)),
            **tick_rules_record(request),
            # Jamais vraie : fausse sur un historique XM au jour non mesuré, sinon absente (non mesuré).
            **({} if server_day_measured(request) else {"server_day_measured": False}),
            **aborted_quality_record(spec, opened.quality),
            **declared_costs_record(request),
        },
        opened_holdout=holdout,
        data_origins=spec.data_origins,
        reproducibility=opened.reproducibility,
        analysis=_analysis(spec, request, opened, f"Interrompu : {error_without_text(error)}. Texte non consigné."),
    )


def load_request_bars(
    request: BacktestRequest, *, catalog: DatasetCatalog, clock: Clock, start: datetime, end: datetime
) -> list[Bar]:
    """Barres des instruments de la demande dans ``[start, end)`` ; l'exposition doit déjà être consignée."""
    bars: list[Bar] = []
    for ref in request.spec.datasets:
        wanted = [symbol for symbol in ref.symbols if symbol in request.instruments]
        if wanted:
            bars += load_dataset_bars(catalog, ref, start=start, end=end, clock=clock, symbols=wanted)
    if not bars:
        raise BacktestError("aucune barre dans la fenêtre lue")
    return bars


def _simulate(
    request: BacktestRequest,
    *,
    catalog: DatasetCatalog,
    clock: Clock,
    start: datetime,
    end: datetime,
    journal_root: Path,
    run_id: UUID,
) -> tuple[dict[RunScenario, RunOutcome], tuple[str, ...], TradingCalendar]:
    spec = request.spec
    assert spec.cost_stress is not None  # noqa: S101 (vérifié par check_request)
    bars = load_request_bars(request, catalog=catalog, clock=clock, start=start, end=end)
    timeframes = request.strategy_factory(spec.seed).timeframes
    series = build_series(bars, timeframes, request.server_day)
    engine = BacktestEngine(
        series,
        request.instruments,
        execution_timeframe=request.execution_timeframe,
        target_rule=target_rule_for(spec.registered_at),
    )
    outcomes: dict[RunScenario, RunOutcome] = {}
    artifacts = []
    directory = journal_root / str(spec.experiment_id) / str(run_id)
    for scenario in scenarios(spec.cost_stress):
        outcome = engine.run(
            request.strategy_factory(spec.seed),
            scenario=scenario,
            sizing=request.sizing,
            trading_start=start,
            trading_end=end,
        )
        outcomes[scenario.name] = outcome
        target = directory / f"{scenario.name.lower()}-trades.parquet"
        digest = write_journal(outcome.trades, target)
        artifacts.append(f"{target.relative_to(journal_root).as_posix()} sha256:{digest}")
    return outcomes, tuple(artifacts), TradingCalendar.from_timestamps(bar.open_time_utc for bar in bars)


def primary_test_metrics(
    spec: ExperimentSpec, values: Sequence[float], bound: BoundThresholds | None
) -> dict[str, JsonValue]:
    """Test principal préenregistré sur les R du scénario ``REALISTIC``, dans l'ordre de fermeture ; un refus
    (étude descriptive, échantillon trop petit, variance nulle, paramètres absents) laisse ``p_value`` vide."""
    if spec.primary_test is None:
        return {"p_value": None, "refused": "étude descriptive : aucun test principal"}
    try:
        outcome = primary_test_outcome(spec, values, bootstrap=None if bound is None else bound.thresholds.bootstrap)
    except ValidationRuleError as error:
        return {"p_value": None, "refused": str(error)}
    return {
        "p_value": outcome.p_value,
        "statistic_name": outcome.statistic_name,
        "statistic": outcome.statistic,
        "estimate": outcome.estimate,
        "n": outcome.n,
        "df": outcome.df,
        "validation_config": None if bound is None else f"{bound.version} sha256:{bound.sha256}",
    }


def _scenario_result(outcome: RunOutcome, summary: dict[str, JsonValue]) -> CostScenarioResult:
    name = outcome.scenario.contract_scenario
    if name is None:
        raise BacktestError("le scénario brut n'est pas un scénario de coûts du contrat")
    return CostScenarioResult(
        scenario=name,
        spread_multiplier=outcome.scenario.spread_multiplier,
        cost_markup=outcome.scenario.cost_markup,
        n_observations=trade_count(outcome),
        metrics=summary,
    )


def _result(
    request: BacktestRequest,
    *,
    outcomes: Mapping[RunScenario, RunOutcome],
    artifacts: tuple[str, ...],
    opened: OpenedRun,
    holdout: SealedSegment | None,
    clock: Clock,
    start: datetime,
    end: datetime,
    bound: BoundThresholds | None,
    calendar: TradingCalendar,
) -> ExperimentResult:
    spec = request.spec
    version = engine_version(request)
    primary = primary_test_metrics(spec, r_values(outcomes["REALISTIC"].trades), bound)
    summaries = {name: summarize(outcome) for name, outcome in outcomes.items()}
    cost_scenarios = tuple(
        _scenario_result(outcome, summaries[name]) for name, outcome in outcomes.items() if name != "GROSS"
    )
    overview: dict[str, JsonValue] = {
        name: {key: summaries[name][key] for key in ("n_trades", "mean_r", "total_r", "net_pnl", "max_drawdown_r")}
        for name in outcomes
    }
    metrics: dict[str, JsonValue] = {
        "execution_kind": EXECUTION_KIND,
        "market_data_origins": [origin.value for origin in spec.data_origins],
        "phase": request.phase,
        "window": [start.isoformat(), end.isoformat()],
        "engine_version": version,
        "hypotheses": [*HYPOTHESES, *(TICK_RULES_HYPOTHESES if version == TICK_RULES_ENGINE_VERSION else ())],
        "gross": summaries["GROSS"],
        "performance_overview": overview,
        "instruments": {
            symbol: {
                "parameters": f"{p.parameters_id}@{p.version}",
                "sha256": p.sha256(),
                "declared_fields": list(p.declared_fields()),
            }
            for symbol, p in sorted(request.instruments.items())
        },
        "sizing": dict(request.sizing.as_config()),
        "execution_costs": execution_costs_status(request.instruments.values()),
        "declared_values": list[JsonValue](declared_values(request.instruments.values())),
        "xm_measurement_references": _measurement_references(request),
        "execution_prudence": execution_prudence(request),
        "execution_basis": execution_basis(request),
        "xm_measurement_absences": {
            symbol: f"{a.consulted_source} (consultée le {a.consulted_at.isoformat()})"
            for symbol, a in sorted(request.xm_measurement_absences.items())
        },
        "primary_test": primary,
        **server_day_record(request),
        **data_quality_record(spec, opened.quality),
        **declared_costs_record(request),
        **gate2_metrics(outcomes, start, end, calendar),
    }
    p_value = primary.get("p_value")
    levels = "Brut : metrics.gross ; net : scénario REALISTIC ; coûts défavorables : SPREAD_STRESS, COST_MARKUP, "
    return ExperimentResult(
        result_id=uuid7(),
        experiment_id=spec.experiment_id,
        completed_at=clock.now(),
        status="COMPLETED",
        decision="INCONCLUSIVE",
        claim=spec.claim,
        n_observations=trade_count(outcomes["REALISTIC"]),
        n_unit="TRADES",
        metrics=metrics,
        cost_scenarios=cost_scenarios,
        p_value=p_value if isinstance(p_value, float) else None,
        opened_holdout=holdout,
        data_origins=spec.data_origins,
        reproducibility=opened.reproducibility,
        analysis=_analysis(spec, request, opened, levels + "COMBINED_STRESS."),
        artifacts=artifacts,
    )
