"""Rapport exploratoire en fichier : un JSON par résultat, que l'API de simulation lit pour l'écran du laboratoire.

Deux versions, convenues avec le lecteur, qui refuse un champ inconnu ou un en-tête différent. La provenance décide :

- ``1.0.0`` : données ``SIMULATED`` seulement ;
- ``2.0.0`` : barres ``XM_DEMO`` de la voie à coûts déclarés seulement. Trois mentions fixes, l'empreinte des
  coûts et le nombre de trades de chaque scénario s'y ajoutent. Sous 30 trades dans un scénario ou dans un tiers de la
  région, tous les montants sont retenus (``amounts_withheld``) : jamais une partie seulement ;
- toute autre provenance, ou un mélange, est refusée avant toute écriture.

Règles communes :

- ``admissibility`` vaut toujours ``NOT_ADMISSIBLE``, et les trois lignes de ``header`` sont celles du texte
  (``exploratory.py``). Aucun champ ``decision`` : ce rapport ne rend aucun verdict ;
- montants, multiplicateur et R moyen en chaînes décimales, sans exposant ; ``mean_r`` est nul sans aucun trade ;
- ni chemin, ni texte libre : ``completed_at``, ``status``, ``n_observations`` et ``n_unit`` sont recopiés du résultat.

Un fichier ne se remplace jamais : il est écrit à côté, puis renommé ``<result_id>.json``. Le dossier existe déjà et
n'est dans aucun dépôt.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Final, get_args

from pydantic import JsonValue

from traderia.core.contracts import DataOrigin
from traderia.core.ports import Clock
from traderia.lab.validation import TradingCalendar

from .costs import RunScenario
from .errors import BacktestError
from .exploratory import EXPLORATORY_TITLE, NO_PROFITABILITY_PROOF, explore
from .gate2 import gate2_subperiods
from .metrics import trade_count
from .runner import COSTS_BASIS_KEY, DECLARED_COSTS_MENTIONS, BacktestReport, BacktestRequest

EXPLORATORY_FILE_VERSION: Final = "1.0.0"
XM_EXPLORATORY_FILE_VERSION: Final = "2.0.0"
MIN_TRADES_FOR_AMOUNTS: Final = 30
"""Sous ce nombre de trades, un montant lu sur des barres XM laisserait approcher un trade isolé : il est retenu."""
_SCENARIOS: Final = tuple(sorted(get_args(RunScenario)))
_AMOUNTS: Final = ("net_realistic", "net_spread_stress", "subperiod_net", "mean_r")
_MEAN_R_STEP: Final = Decimal("0.000001")


class ExploratoryFileError(BacktestError):
    """Rapport exploratoire qui ne peut pas s'écrire en fichier."""


def _moment(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _amount(value: Decimal) -> str:
    return format(value, "f")


def _trades_by_third(report: BacktestReport, calendar: TradingCalendar) -> list[int]:
    """Positions du scénario réaliste par tiers de la région, rangées comme la porte 2 : au tiers de leur dernière
    fermeture."""
    closed: dict[int, datetime] = {}
    for trade in report.outcomes["REALISTIC"].trades:
        closed[trade.ticket] = max(trade.closed_at, closed.get(trade.ticket, trade.closed_at))
    starts = [p.segment.start for p in gate2_subperiods(calendar, report.exposure.start, report.exposure.end)]
    counts = [0] * len(starts)
    for moment in closed.values():
        counts[max(index for index, start in enumerate(starts) if start <= moment)] += 1
    return counts


def _xm_fields(
    request: BacktestRequest, report: BacktestReport, calendar: TradingCalendar, common: dict[str, JsonValue]
) -> dict[str, JsonValue]:
    """Champs propres à la version ``2.0.0`` ; les montants y sont tous présents, ou tous nuls."""
    if set(report.outcomes) != set(_SCENARIOS) or len(request.instruments) != 1:
        raise ExploratoryFileError("barres XM : les cinq scénarios et un seul instrument par fichier")
    counts: dict[str, int] = {name: trade_count(outcome) for name, outcome in sorted(report.outcomes.items())}
    withheld = min(*counts.values(), *_trades_by_third(report, calendar)) < MIN_TRADES_FOR_AMOUNTS
    if not withheld and common["mean_r"] is None:
        raise ExploratoryFileError("R moyen absent : montants incomplets")
    (parameters,) = request.instruments.values()
    return {
        "schema_version": XM_EXPLORATORY_FILE_VERSION,
        "mentions": list[JsonValue](DECLARED_COSTS_MENTIONS),
        "scenario_trades": dict[str, JsonValue](counts),
        "amounts_withheld": "UNDER_30_TRADES" if withheld else None,
        "costs": {
            "costs_id": parameters.parameters_id,
            "version": parameters.version,
            "content_sha256": parameters.sha256(),
        },
        **(dict.fromkeys(_AMOUNTS) if withheld else {}),
    }


def exploratory_document(
    request: BacktestRequest, report: BacktestReport, calendar: TradingCalendar, *, clock: Clock
) -> dict[str, JsonValue]:
    """Contenu du fichier. ``request`` est la demande qui a produit ``report`` : elle donne la stratégie, l'unité
    d'exécution, la devise et le jeu ; les mesures viennent toutes de ``explore``."""
    spec, result, code = request.spec, report.result, report.result.reproducibility
    if code is None:  # essai abandonné avant exécution : le contrat ne l'admet pas ailleurs
        raise ExploratoryFileError(f"résultat {result.status} : seul un résultat complet s'écrit")
    if result.experiment_id != spec.experiment_id or code.spec_sha256 != spec.spec_sha256:
        raise ExploratoryFileError("la demande n'est pas celle qui a produit ce résultat")
    origins = {*result.data_origins, *(ref.data_origin for ref in spec.datasets)}
    declared_costs = request.declared_xm_costs and COSTS_BASIS_KEY in result.metrics
    if origins != {DataOrigin.SIMULATED} and not (origins == {DataOrigin.XM_DEMO} and declared_costs):
        raise ExploratoryFileError("données SIMULATED seulement, ou barres XM_DEMO à coûts déclarés")
    if result.status != "COMPLETED":
        raise ExploratoryFileError(f"résultat {result.status} : seul un résultat complet s'écrit")
    if code.code_dirty:
        raise ExploratoryFileError("code modifié depuis son commit : code_ref ne désignerait pas le code exécuté")
    currencies = sorted({parameters.account_currency for parameters in request.instruments.values()})
    if len(spec.datasets) != 1 or len(currencies) != 1:
        raise ExploratoryFileError("un seul jeu de données et une seule devise par fichier")
    found, dataset = explore(report, calendar), spec.datasets[0]
    mean_r = None if found.mean_r is None else _amount(Decimal(repr(found.mean_r)).quantize(_MEAN_R_STEP))
    document: dict[str, JsonValue] = {
        "schema_version": EXPLORATORY_FILE_VERSION,
        "experiment_id": str(found.experiment_id),
        "result_id": str(found.result_id),
        "generated_at": _moment(clock.now()),
        "completed_at": _moment(result.completed_at),
        "status": result.status,
        "data_origin": found.data_origin.value,
        "admissibility": "NOT_ADMISSIBLE",
        "header": [found.origin_line, EXPLORATORY_TITLE, NO_PROFITABILITY_PROOF],
        "strategy": {
            "strategy_id": spec.strategy_id,
            "version": spec.strategy_version,
            "timeframe": request.execution_timeframe,
        },
        "start": _moment(found.start),
        "end": _moment(found.end),
        "trading_days": found.trading_days,
        "trading_days_before_seen": found.trading_days_before_seen,
        "n_trades": found.n_trades,
        "n_observations": result.n_observations,
        "n_unit": result.n_unit,
        "net_realistic": _amount(found.net_realistic),
        "net_spread_stress": _amount(found.net_spread_stress),
        "spread_multiplier": _amount(found.spread_multiplier),
        "subperiod_net": [_amount(net) for net in found.subperiod_net],
        "mean_r": mean_r,
        "currency": currencies[0],
        "dataset": {
            "dataset_id": dataset.dataset_id,
            "version": dataset.version,
            "content_sha256": dataset.content_sha256,
        },
        "code_ref": code.code_ref,
    }
    return document if origins == {DataOrigin.SIMULATED} else document | _xm_fields(request, report, calendar, document)


def write_exploratory_file(
    request: BacktestRequest, report: BacktestReport, calendar: TradingCalendar, *, clock: Clock, folder: Path
) -> Path:
    """Écrit ``<result_id>.json`` dans ``folder``. Tout refus précède l'écriture ; un fichier présent n'est ni remplacé
    ni complété. Un ``.part`` laissé par une coupure n'est jamais lu, et bloque ce seul résultat jusqu'à examen."""
    document = exploratory_document(request, report, calendar, clock=clock)
    target = folder.resolve()
    if not target.is_dir():
        raise ExploratoryFileError("dossier des rapports absent")
    if any((parent / ".git").exists() for parent in (target, *target.parents)):
        raise ExploratoryFileError("dossier des rapports dans un dépôt")
    path = target / f"{report.result.result_id}.json"
    part = path.with_suffix(".part")
    if path.exists() or part.exists():
        raise ExploratoryFileError("rapport déjà écrit pour ce résultat")
    with part.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(document, ensure_ascii=False, indent=2) + "\n")
    part.rename(path)
    return path


__all__ = [
    "EXPLORATORY_FILE_VERSION",
    "MIN_TRADES_FOR_AMOUNTS",
    "XM_EXPLORATORY_FILE_VERSION",
    "ExploratoryFileError",
    "exploratory_document",
    "write_exploratory_file",
]
