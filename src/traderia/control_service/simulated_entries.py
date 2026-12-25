"""Entrées du service **simulé** : la seule stratégie déclarée, et des ordres au marché seulement.

- ``DeclaredStrategy`` rend le statut et l'horizon d'une **même** déclaration (``SimulationStatus``). Toute autre
  stratégie, ou toute autre version, n'a ni statut ni horizon : leurs règles refusent. Ce n'est pas un statut du
  laboratoire, et le journal des statuts n'est pas lu.
- ``MarketEntriesOnly`` refuse une ouverture à cours limité ou à seuil, sans la juger, sous le code du service qui
  l'emploie : ``ORDER_TYPE_NOT_SIMULATED`` ici, ``ORDER_TYPE_NOT_HANDLED`` au service XM. Aucun ordre d'ouverture ne
  reste donc en attente chez le courtier factice. **Écart** : l'annulation d'un tel ordre à l'arrêt, par commande
  signée, n'est pas écrite. S'il en existait un, la fin de la session serait non constatée.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from traderia.control.simulation import SimulationStatus
from traderia.control_service.outcomes import Judgement, JudgementLog, NotJudged, NotJudgedCode
from traderia.core.contracts import OrderType, StrategyHorizon, TradeIntent


class DeclaredStrategy:
    """``StatusJournalPort`` et ``HorizonPort`` d'une session simulée."""

    def __init__(self, declared: SimulationStatus) -> None:
        self._declared = declared

    def _is(self, strategy_id: str, version: str) -> bool:
        return (strategy_id, version) == (self._declared.strategy_id, self._declared.version)

    def verified_status(
        self, strategy_id: str, version: str, public_keys: Mapping[str, Ed25519PublicKey]
    ) -> SimulationStatus | None:
        del public_keys  # aucune décision signée n'est lue : ce statut n'admet rien
        return self._declared if self._is(strategy_id, version) else None

    def registered_horizon(self, strategy_id: str, version: str) -> StrategyHorizon | None:
        return self._declared.horizon if self._is(strategy_id, version) else None


class MarketEntriesOnly:
    """``log`` est celui du juge, pour que le refus se compte avec les autres. ``code`` : le service qui refuse."""

    def __init__(
        self,
        judge: Callable[[TradeIntent], Judgement],
        log: JudgementLog,
        code: NotJudgedCode = NotJudgedCode.ORDER_TYPE_NOT_SIMULATED,
    ) -> None:
        self._judge = judge
        self._log = log
        self._code = code

    def judge(self, intent: TradeIntent) -> Judgement:
        if intent.order_type is OrderType.MARKET:
            return self._judge(intent)
        refused = NotJudged(intent.account_ref, intent.intent_id, self._code)
        self._log.record(refused)
        return refused


__all__ = ["DeclaredStrategy", "MarketEntriesOnly"]
