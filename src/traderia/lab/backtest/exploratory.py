"""Rapport exploratoire, distinct de la porte 2 et jamais admissible.

Il présente les **mêmes mesures** que la porte 2, recopiées de ``assess_gate2`` sur les trois tiers de la région lue :
gain net après coûts, gain net avec des spreads multipliés par au moins 1,5, gain net de chaque tiers, nombre de
trades, R moyen. Il ne rend **aucun verdict** : ni critère tenu, ni seuil relâché, ni admission. Les seuils de la porte
2 n'y sont cités que comme références.

Différence avec la porte 2 : il s'exécute aussi sous la profondeur de 520 jours de trading, et le dit. Une région de
moins de trois jours de trading est refusée par ``assess_gate2``.

Sur des barres XM, le texte retient les montants comme celui de la porte 2 : sous 30 trades dans un scénario ou dans un
tiers, il n'en donne que le nombre. À coûts déclarés, il porte les trois mentions de la voie.

Embargo : une région qui chevauche la période déjà vue par le cadrage (de ``GATE2_EXPOSED_FROM`` à ``SEEN_UNTIL``) est
refusée avant toute mesure ; un backtest sur cette période serait une exposition nouvelle, qu'aucune base persistante
n'enregistre ici. Les blocs d'avant et d'après restent lisibles, chacun séparément.

La provenance se lit dans le résultat (la plus faible de ses ``data_origins``) et ouvre le texte (règle 8).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Final
from uuid import UUID

from traderia.core.contracts import DataOrigin
from traderia.lab.validation import TradingCalendar

from .errors import BacktestError
from .gate2 import (
    AMOUNTS_WITHHELD,
    GATE2_EXPOSED_FROM,
    GATE2_MIN_DEPTH_TRADING_DAYS,
    GATE2_MIN_TRADES,
    SPREAD_NOTE,
    assess_gate2,
    gate2_depth,
    gate2_subperiods,
    mentions_lines,
)
from .runner import BacktestReport

EXPLORATORY_TITLE: Final = "Rapport exploratoire, non admissible"
NO_PROFITABILITY_PROOF: Final = "Ce rapport ne prouve aucune rentabilité réelle."
SEEN_UNTIL: Final = datetime(2026, 5, 25, tzinfo=UTC)
"""Fin exclue de la période déjà vue par le cadrage : expositions déclarées pour EURUSD dans
``research/declarations/cadrage-ftmo.yaml`` (coûts jusqu'au 2026-05-25). Ne change que par décision du propriétaire ;
un test la relie à cette déclaration."""


class ExploratoryError(BacktestError):
    """Rapport exploratoire impossible : région sous embargo."""


@dataclass(frozen=True, slots=True)
class ExploratoryReport:
    """Mesures et profondeur ; aucune méthode ne juge ni ne change un statut."""

    experiment_id: UUID
    result_id: UUID
    data_origin: DataOrigin
    origin_line: str  # première ligne du rapport de la porte 2 : provenance et bandeau
    start: datetime
    end: datetime
    trading_days: int
    trading_days_before_seen: int
    n_trades: int
    net_realistic: Decimal
    net_spread_stress: Decimal
    spread_multiplier: Decimal
    subperiod_net: tuple[Decimal, ...]
    mean_r: float | None
    amounts_withheld: bool  # barres XM et trop peu de trades, comme la porte 2
    mentions: tuple[str, ...]

    def text(self) -> str:
        """Rapport en français : la provenance, le titre fixe, puis la mention sur la rentabilité."""
        mean_r = "—" if self.mean_r is None else f"{self.mean_r:.3f}"
        depth = (
            "profondeur insuffisante pour la porte 2"
            if self.trading_days_before_seen < GATE2_MIN_DEPTH_TRADING_DAYS
            else "profondeur de la porte 2 atteinte"
        )
        trades = f"Trades : {self.n_trades} trades ({GATE2_MIN_TRADES} exigés par la porte 2)"
        amounts = [
            f"{trades} ; R moyen : {mean_r}.",
            f"Gain net après coûts : {self.net_realistic}.",
            f"Gain net, spreads × {self.spread_multiplier} (1,5 au moins pour la porte 2) : {self.net_spread_stress}.",
            "Gain net par tiers : " + " ; ".join(str(net) for net in self.subperiod_net) + ".",
        ]
        return "\n".join(
            [
                self.origin_line,
                EXPLORATORY_TITLE,
                NO_PROFITABILITY_PROOF,
                *mentions_lines(self.mentions),
                f"Expérience {self.experiment_id}, résultat {self.result_id} ; région du "
                f"{self.start.isoformat()} au {self.end.isoformat()}.",
                f"Profondeur : {self.trading_days} jours de trading lus, dont {self.trading_days_before_seen} avant le "
                f"{GATE2_EXPOSED_FROM:%Y-%m-%d} ({GATE2_MIN_DEPTH_TRADING_DAYS} exigés par la porte 2) : {depth}.",
                *([trades + ".", AMOUNTS_WITHHELD] if self.amounts_withheld else amounts),
                SPREAD_NOTE + ".",
                "Aucune admission : ce rapport ne décide rien ; l'entrée en démo passe par la porte 2 et par le "
                "propriétaire.",
            ]
        )


def _check_embargo(start: datetime, end: datetime) -> None:
    if start < SEEN_UNTIL and end > GATE2_EXPOSED_FROM:
        raise ExploratoryError(
            f"période déjà vue (embargo) : la région du {start.isoformat()} au {end.isoformat()} chevauche "
            f"{GATE2_EXPOSED_FROM:%Y-%m-%d} → {SEEN_UNTIL:%Y-%m-%d} ; lire le bloc d'avant ou celui d'après"
        )


def explore(report: BacktestReport, calendar: TradingCalendar) -> ExploratoryReport:
    """Mesures de la porte 2 sur la région lue par ``report``, présentées sans verdict ; ``calendar`` est le
    calendrier de trading des barres lues."""
    start, end = report.exposure.start, report.exposure.end
    _check_embargo(start, end)
    gate = assess_gate2(report, gate2_subperiods(calendar, start, end))
    before = gate2_depth(calendar, start, min(end, GATE2_EXPOSED_FROM)) if start < GATE2_EXPOSED_FROM else 0
    return ExploratoryReport(
        experiment_id=gate.experiment_id,
        result_id=gate.result_id,
        data_origin=gate.data_origin,
        origin_line=gate.text().splitlines()[0],
        start=start,
        end=end,
        trading_days=gate2_depth(calendar, start, end),
        trading_days_before_seen=before,
        n_trades=gate.n_trades,
        net_realistic=gate.net_realistic,
        net_spread_stress=gate.net_spread_stress,
        spread_multiplier=gate.spread_multiplier,
        subperiod_net=gate.subperiod_net,
        mean_r=gate.mean_r,
        amounts_withheld=gate.amounts_withheld,
        mentions=gate.mentions,
    )
