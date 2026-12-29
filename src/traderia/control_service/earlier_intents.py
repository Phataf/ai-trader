"""Au démarrage, aucune ouverture tant qu'une **autre** intention plus ancienne que le service n'a pas son issue.

Un service coupé entre un refus et sa trace n'a rien laissé en base : seule l'intention sans issue le montre. Le
jugement a lieu normalement. S'il accepte alors qu'une autre intention d'avant le démarrage reste sans issue,
l'ouverture est retenue sous ``EARLIER_INTENT_UNPROVEN`` : un fait indispensable manque. Un refus reste un refus.

``holds`` dit la même chose **avant** le jugement, sans rien écrire : le service XM ne lit pas les faits du courtier
pour une intention qui serait retenue de toute façon. Le contrôle après le jugement reste.

L'intention jugée ne se compte pas elle-même : la dernière qui reste est donc jugée, et le compte ne se bloque pas. Une
fois la liste vide, elle n'est plus relue.
"""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from traderia.control_service.outcomes import Judged, Judgement, NotJudged, NotJudgedCode, ReadPiece
from traderia.core.contracts import ComplianceStatus, RiskDecisionStatus, TradeIntent
from traderia.observability.logging import get_logger

_log = get_logger(__name__)


class EarlierIntents:
    """``waiting`` rend les intentions d'avant le démarrage encore sans issue ; ``None`` : illisibles."""

    def __init__(
        self, judge: Callable[[TradeIntent], Judgement], *, waiting: Callable[[], frozenset[UUID] | None]
    ) -> None:
        self._judge, self._waiting = judge, waiting
        self._cleared = False

    def judge(self, intent: TradeIntent) -> Judgement:
        judged = self._judge(intent)
        if self._cleared or not isinstance(judged, Judged) or not _accepted(judged):
            return judged
        waiting = self._others(intent.intent_id)
        if waiting is None:
            return _held(intent, NotJudgedCode.READ_FAILED, ReadPiece.EARLIER_OUTCOMES)
        if waiting:
            return _held(intent, NotJudgedCode.EARLIER_INTENT_UNPROVEN, None)
        return judged

    def holds(self, intent_id: UUID) -> bool:
        """Une **autre** intention d'avant le démarrage est encore sans issue. Illisible : ``False`` ; ``judge`` le
        dira."""
        return not self._cleared and bool(self._others(intent_id))

    def _others(self, intent_id: UUID) -> frozenset[UUID] | None:
        waiting = self._waiting()
        if waiting is None:
            return None
        self._cleared = not waiting
        return waiting - {intent_id}


def _held(intent: TradeIntent, code: NotJudgedCode, cause: ReadPiece | None) -> NotJudged:
    _log.warning(
        "earlier_intents.opening_held", account_ref=intent.account_ref, intent_id=str(intent.intent_id), code=code.value
    )
    return NotJudged(intent.account_ref, intent.intent_id, code, cause)


def _accepted(judged: Judged) -> bool:
    return (
        judged.risk.status is not RiskDecisionStatus.REJECTED and judged.compliance.status is ComplianceStatus.ALLOWED
    )


__all__ = ["EarlierIntents"]
