"""Compte rendu d'une séance de trading simulé (MVP 3) : R par trade et repli en R, jamais un montant.

Une séance simulée n'est ni une qualification ni une mesure XM ; l'en-tête le dit, comme champ du JSON et comme
première ligne du Markdown. Seule la provenance ``SIMULATED`` est admise. Le R d'un trade se lit sur ses prix d'entrée,
de stop et de sortie ; le repli est la plus forte baisse de la somme des R, dans l'ordre des sorties. Deux comptes
rendus d'une même séance sont identiques octet pour octet, quel que soit le contexte décimal de l'appelant.

Ce module ne dépend que du noyau : il ne lit ni le courtier, ni le contrôle, ni le coffre-fort.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from typing import Final, Literal, get_args

from traderia.core.contracts import DataOrigin, Side
from traderia.core.contracts.market import Timeframe

HEADER: Final = "session simulée — aucune stratégie qualifiée, aucune mesure XM"
LIMITS: Final = (
    "statut et horizon des stratégies répondus par le banc de test, pas par le journal de la bibliothèque",
    "courtier factice : exécution au prix du tick, sans glissement ni requote",
    "R calculé sur les prix d'entrée, de stop et de sortie, hors commissions",
)
R_QUANTUM: Final = Decimal("0.01")
_CONTEXT: Final = Context(prec=34, rounding=ROUND_HALF_EVEN)

ExitReason = Literal["STOP", "TARGET"]


class SimulatedSessionError(ValueError):
    """Compte rendu incohérent ou hors de la provenance simulée ; porte toutes les raisons."""

    def __init__(self, refusals: Sequence[str]) -> None:
        super().__init__("; ".join(refusals))
        self.refusals = tuple(refusals)


def _aware(moment: datetime) -> bool:
    return moment.tzinfo is not None and moment.utcoffset() is not None


@dataclass(frozen=True, slots=True, kw_only=True)
class ClosedTrade:
    """Un trade fermé par le serveur, à son stop ou à son objectif."""

    strategy_id: str
    side: Side
    opened_at: datetime
    closed_at: datetime
    entry: Decimal
    stop: Decimal
    target: Decimal
    exit: Decimal
    exit_reason: ExitReason
    volume_lots: Decimal

    def __post_init__(self) -> None:
        refusals = []
        if not self.strategy_id:
            refusals.append("stratégie absente")
        if not (_aware(self.opened_at) and _aware(self.closed_at)):
            refusals.append("heure sans fuseau")
        elif self.closed_at < self.opened_at:
            refusals.append("sortie avant l'entrée")
        if min(self.entry, self.stop, self.target, self.exit) <= 0:
            refusals.append("prix nul ou négatif")
        elif self._sign * (self.entry - self.stop) <= 0:
            refusals.append("stop à distance nulle ou du mauvais côté")
        if self.volume_lots <= 0:
            refusals.append("volume nul ou négatif")
        if self.exit_reason not in get_args(ExitReason):
            refusals.append(f"sortie {self.exit_reason} inconnue")
        if refusals:
            raise SimulatedSessionError(refusals)

    @property
    def _sign(self) -> int:
        return 1 if self.side is Side.BUY else -1

    @property
    def r_multiple(self) -> Decimal:
        with localcontext(_CONTEXT):
            risk = self._sign * (self.entry - self.stop)
            return (self._sign * (self.exit - self.entry) / risk).quantize(R_QUANTUM)


def max_drawdown_r(trades: Sequence[ClosedTrade]) -> Decimal:
    """Plus forte baisse de la somme des R depuis son sommet, en partant de zéro."""
    with localcontext(_CONTEXT):
        total = peak = deepest = Decimal(0)
        for trade in trades:
            total += trade.r_multiple
            peak = max(peak, total)
            deepest = max(deepest, peak - total)
        return deepest.quantize(R_QUANTUM)


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionRecord:
    """Ce qu'une séance simulée a fait : intentions, signatures, envois, refus par règle, trades fermés."""

    data_origin: DataOrigin
    seed: int
    symbol: str
    timeframe: Timeframe
    bar_count: int
    strategies: tuple[tuple[str, str], ...]  # (identifiant, version)
    intents: int
    signed: int
    sent: int
    refusals: tuple[tuple[str, int], ...]  # (règle, nombre)
    trades: tuple[ClosedTrade, ...]
    open_positions: int

    def __post_init__(self) -> None:
        refusals = []
        if self.data_origin is not DataOrigin.SIMULATED:
            refusals.append(f"provenance {self.data_origin} refusée : séance simulée seulement")
        if self.seed < 0:
            refusals.append("graine négative")
        if not self.symbol:
            refusals.append("symbole absent")
        if self.bar_count <= 0:
            refusals.append("aucune barre")
        if not self.strategies:
            refusals.append("aucune stratégie")
        if min(self.intents, self.signed, self.sent, self.open_positions) < 0:
            refusals.append("compte négatif")
        if self.signed > self.intents:
            refusals.append("plus de commandes signées que d'intentions")
        if self.sent > self.signed:
            refusals.append("plus d'envois que de commandes signées")
        if any(count <= 0 for _, count in self.refusals):
            refusals.append("règle de refus comptée zéro fois")
        if any(a.closed_at > b.closed_at for a, b in zip(self.trades, self.trades[1:], strict=False)):
            refusals.append("trades hors de l'ordre des sorties")
        if refusals:
            raise SimulatedSessionError(refusals)

    def payload(self) -> dict[str, object]:
        return {
            "header": HEADER,
            "data_origin": self.data_origin.value,
            "seed": self.seed,
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "bar_count": self.bar_count,
            "strategies": [{"strategy_id": s, "version": v} for s, v in self.strategies],
            "intents": self.intents,
            "signed": self.signed,
            "sent": self.sent,
            "refusals": dict(self.refusals),
            "trades": [
                {
                    "strategy_id": t.strategy_id,
                    "side": t.side.value,
                    "opened_at": t.opened_at.isoformat(),
                    "closed_at": t.closed_at.isoformat(),
                    "entry": str(t.entry),
                    "stop": str(t.stop),
                    "target": str(t.target),
                    "exit": str(t.exit),
                    "exit_reason": t.exit_reason,
                    "volume_lots": str(t.volume_lots),
                    "r_multiple": str(t.r_multiple),
                }
                for t in self.trades
            ],
            "open_positions": self.open_positions,
            "max_drawdown_r": str(max_drawdown_r(self.trades)),
            "limits": list(LIMITS),
        }


def to_json(record: SessionRecord) -> str:
    return json.dumps(record.payload(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def to_markdown(record: SessionRecord) -> str:
    lines = [
        f"# {HEADER}",
        "",
        f"- Provenance : {record.data_origin.value}",
        f"- Graine : {record.seed}",
        f"- Symbole : {record.symbol}, barres {record.timeframe} : {record.bar_count}",
        "- Stratégies : " + ", ".join(f"{s} {v}" for s, v in record.strategies),
        f"- Intentions : {record.intents} ; signées : {record.signed} ; envoyées : {record.sent}",
        f"- Positions encore ouvertes à la fin : {record.open_positions}",
        f"- Repli maximal : {max_drawdown_r(record.trades)} R",
        "",
        "## Refus par règle",
        "",
    ]
    lines += [f"- `{rule}` : {count}" for rule, count in record.refusals] or ["- aucun"]
    lines += ["", "## Trades fermés", ""]
    if record.trades:
        lines += [
            "| Stratégie | Sens | Entrée (UTC) | Sortie (UTC) | Entrée | Stop | Objectif | Sortie | Motif | Lots | R |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        lines += [
            f"| {t.strategy_id} | {t.side.value} | {t.opened_at.isoformat()} | {t.closed_at.isoformat()} | {t.entry} "
            f"| {t.stop} | {t.target} | {t.exit} | {t.exit_reason} | {t.volume_lots} | {t.r_multiple} |"
            for t in record.trades
        ]
    else:
        lines.append("Aucun trade fermé.")
    lines += ["", "## Limites", ""]
    lines += [f"- {limit}" for limit in LIMITS]
    return "\n".join(lines) + "\n"
