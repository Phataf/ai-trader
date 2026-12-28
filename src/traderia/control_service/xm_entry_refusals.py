"""Entrées qu'un compte XM refuse sans les juger : aucun fait n'y changerait rien, le prix est en pause, ou rien ne
borne le prix d'exécution.

Trois enveloppes autour du jugement, comme ``MarketEntriesOnly`` : elles répondent ``NotJudged``, le comptent dans le
journal du juge, et ne lisent rien elles-mêmes.

- ``FactlessRefusals`` : une intention d'un autre compte, échue, ou retenue par une intention d'avant le démarrage.
  Rien ne se lit au terminal pour elle. Jugée sans faits, elle serait dite « lecture en échec » : une fausse cause ;
- ``PricedEntriesOnly`` : un symbole dont le prix est en pause ne donne aucune entrée ;
- ``BoundedEntriesOnly`` : la règle est ``check_entry_order_type`` (ADR 0050). Un mode d'exécution où le courtier ignore
  l'écart demandé refuse toute entrée au marché. Caractéristiques illisibles : même refus que toute lecture manquante.

**Ce refus n'est pas le seul.** Le mode peut changer entre le jugement et l'envoi : la même règle s'applique de nouveau
à la préparation de l'ordre. Et il ne suffit pas : la taille au pire prix et la borne signée restent à faire.
"""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from traderia.control.risk.worst_price import check_entry_order_type
from traderia.control_service.outcomes import Judgement, JudgementLog, NotJudged, NotJudgedCode, ReadPiece
from traderia.core.contracts import SymbolSpec, TradeIntent
from traderia.core.ports import Clock
from traderia.observability.logging import get_logger

_log = get_logger(__name__)

Judge = Callable[[TradeIntent], Judgement]


class FactlessRefusals:
    """``why`` sert deux fois, avec la même règle : à choisir l'intention sans rien lire pour elle, puis à la refuser
    sous sa vraie cause. ``held`` : une autre intention d'avant le démarrage attend encore son issue."""

    def __init__(
        self, judge: Judge, log: JudgementLog, *, account_ref: str, clock: Clock, held: Callable[[UUID], bool]
    ) -> None:
        self._judge, self._log = judge, log
        self._ref, self._clock, self._held = account_ref, clock, held

    def why(self, intent: TradeIntent) -> NotJudgedCode | None:
        if intent.account_ref != self._ref:
            return NotJudgedCode.ACCOUNT_UNEXPECTED
        if intent.expires_at <= self._clock.now():
            return NotJudgedCode.INTENT_EXPIRED
        return NotJudgedCode.EARLIER_INTENT_UNPROVEN if self._held(intent.intent_id) else None

    def judge(self, intent: TradeIntent) -> Judgement:
        code = self.why(intent)
        return self._judge(intent) if code is None else _refused(self._log, intent, code, None)


class PricedEntriesOnly:
    """``paused`` : vrai si le prix de ce symbole est en pause. Ne lit rien."""

    def __init__(self, judge: Judge, log: JudgementLog, *, paused: Callable[[str], bool]) -> None:
        self._judge, self._log, self._paused = judge, log, paused

    def judge(self, intent: TradeIntent) -> Judgement:
        if not self._paused(intent.symbol):
            return self._judge(intent)
        return _refused(self._log, intent, NotJudgedCode.READ_FAILED, ReadPiece.BROKER)


class BoundedEntriesOnly:
    """``spec`` : caractéristiques lues à cet instant ; ``None`` si la lecture a échoué."""

    def __init__(self, judge: Judge, log: JudgementLog, *, spec: Callable[[str], SymbolSpec | None]) -> None:
        self._judge, self._log, self._spec = judge, log, spec

    def judge(self, intent: TradeIntent) -> Judgement:
        spec = self._spec(intent.symbol)
        if spec is None:
            return _refused(self._log, intent, NotJudgedCode.READ_FAILED, ReadPiece.BROKER)
        check = check_entry_order_type(order_type=intent.order_type, execution_mode=spec.execution_mode)
        if check.passed:
            return self._judge(intent)
        _log.warning(
            "xm_entry_refusals.price_not_bounded",
            account_ref=intent.account_ref,
            intent_id=str(intent.intent_id),
            execution_mode=spec.execution_mode.value,
        )
        return _refused(self._log, intent, NotJudgedCode.PRICE_NOT_BOUNDED, None)


def _refused(log: JudgementLog, intent: TradeIntent, code: NotJudgedCode, cause: ReadPiece | None) -> NotJudged:
    refused = NotJudged(intent.account_ref, intent.intent_id, code, cause)
    log.record(refused)
    return refused


__all__ = ["BoundedEntriesOnly", "FactlessRefusals", "PricedEntriesOnly"]
