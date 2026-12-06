"""Contrôle du budget global de perte du réel (jalon 1.1, étape 6 ; ADR 0030). Déterministe, sans IA.

- La consommation de chaque mandat réel est enregistrée dans un journal chaîné ; elle ne diminue jamais (les gains
  d'un mandat ne compensent pas les pertes d'un autre, un mandat clos reste compté).
- L'état (``GlobalLossBudgetState``) se reconstruit à partir de ce journal et du budget **en vigueur** dans le
  registre anti-rejeu. Pas de budget en vigueur : ``GlobalBudgetUnavailableError`` (échec fermé).
- Dès que la consommation atteint le plafond en vigueur, un verrou est écrit. Il ne se lève que si une version
  **ultérieure** du budget, en vigueur (une hausse attend 24 heures dans le registre), dépasse la consommation.
- Toute vérification d'entrée réelle passe d'abord par ``ensure_real_trading_unlocked`` : tant que le réel est
  verrouillé (ADR 0006 et 0026), elle lève ``RealTradingLockedError``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import suppress
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from traderia.control.registry import DocumentRegistry
from traderia.core.contracts import (
    GlobalLossBudget,
    GlobalLossBudgetState,
    Mandate,
    MandateLossConsumption,
    real_loss_budget_refusals,
)
from traderia.core.safety import ensure_real_trading_unlocked
from traderia.storage.chained_log import ChainedLog, ChainedStream, Record


class GlobalBudgetUnavailableError(Exception):
    """Aucun budget global en vigueur, ou journal illisible : aucune entrée réelle."""


class LossConsumptionDecreaseError(Exception):
    """Une consommation de budget de perte ne diminue jamais."""


def _consumptions(records: Sequence[Record], budget_id: str) -> dict[tuple[str, str], MandateLossConsumption]:
    latest: dict[tuple[str, str], MandateLossConsumption] = {}
    for record in records:
        body = record.body
        if body.get("kind") == "consumption" and body.get("budget_id") == budget_id:
            item = MandateLossConsumption.model_validate(body["consumption"])
            latest[(item.mandate_id, item.account_ref)] = item
    return latest


def _latch(records: Sequence[Record], budget_id: str) -> tuple[datetime, int] | None:
    found: tuple[datetime, int] | None = None
    for record in records:
        body = record.body
        if body.get("kind") == "latch" and body.get("budget_id") == budget_id:
            found = (datetime.fromisoformat(str(body["at"])), int(body["budget_version"]))
    return found


def entry_refusals(state: GlobalLossBudgetState, *, new_risk: Decimal) -> tuple[str, ...]:
    """Motifs de refus d'une nouvelle entrée réelle de risque ``new_risk`` (vide = admise par le budget global)."""
    reasons: list[str] = []
    if state.entries_locked:
        reasons.append("budget global de perte atteint : entrées réelles verrouillées")
    if new_risk > state.headroom:
        reasons.append("le risque de l'entrée dépasse la marge du budget global (tous stops touchés)")
    return tuple(reasons)


class GlobalBudgetTracker:
    def __init__(self, path: Path | ChainedStream, budgets: DocumentRegistry[GlobalLossBudget]) -> None:
        self._log: ChainedStream = ChainedLog(path) if isinstance(path, Path) else path
        self._budgets = budgets

    def _budget(self, budget_id: str, now: datetime) -> GlobalLossBudget:
        budget = self._budgets.active(budget_id, now)
        if budget is None:
            raise GlobalBudgetUnavailableError(f"aucun budget global « {budget_id} » en vigueur : refus")
        return budget

    def record(self, budget_id: str, consumption: MandateLossConsumption, *, now: datetime) -> None:
        """Enregistre la consommation d'un mandat (toujours, même sans budget en vigueur : une perte constatée ne se
        perd jamais), puis pose le verrou si le plafond en vigueur est atteint."""

        def build(records: Sequence[Record]) -> Mapping[str, Any]:
            previous = _consumptions(records, budget_id).get((consumption.mandate_id, consumption.account_ref))
            if previous is not None and consumption.loss_budget_consumed < previous.loss_budget_consumed:
                raise LossConsumptionDecreaseError(
                    f"consommation du mandat {consumption.mandate_id} en baisse : refusée"
                )
            return {
                "kind": "consumption",
                "budget_id": budget_id,
                "at": now.isoformat(),
                "consumption": consumption.model_dump(mode="json"),
            }

        self._log.append(build)
        self._latch_if_reached(budget_id, now)

    def _latch_if_reached(self, budget_id: str, now: datetime) -> None:
        budget = self._budgets.active(budget_id, now)
        if budget is None:
            return

        def build(records: Sequence[Record]) -> Mapping[str, Any]:
            consumed = sum((c.loss_budget_consumed for c in _consumptions(records, budget_id).values()), Decimal(0))
            if consumed < budget.total_usd or self._latched(records, budget_id, budget, consumed) is not None:
                raise _NothingToWriteError
            return {"kind": "latch", "budget_id": budget_id, "budget_version": budget.version, "at": now.isoformat()}

        with suppress(_NothingToWriteError):
            self._log.append(build)

    @staticmethod
    def _latched(
        records: Sequence[Record], budget_id: str, budget: GlobalLossBudget, consumed: Decimal
    ) -> datetime | None:
        latch = _latch(records, budget_id)
        if latch is None:
            return None
        at, version = latch
        if budget.version > version and budget.total_usd > consumed:
            return None  # levé par une version ultérieure en vigueur, au-dessus de la consommation
        return at

    def state(self, budget_id: str, now: datetime) -> GlobalLossBudgetState:
        budget = self._budget(budget_id, now)
        self._latch_if_reached(budget_id, now)
        records = self._log.read()
        mandates = tuple(_consumptions(records, budget_id).values())
        consumed = sum((m.loss_budget_consumed for m in mandates), Decimal(0))
        return GlobalLossBudgetState(
            budget_id=budget_id,
            budget_version=budget.version,
            as_of=now,
            total_usd=budget.total_usd,
            mandates=mandates,
            exhausted_at=self._latched(records, budget_id, budget, consumed),
        )

    def check_real_entry(
        self, budget_id: str, *, mandates: Sequence[Mandate], new_risk: Decimal, now: datetime
    ) -> tuple[str, ...]:
        """Vérification d'une entrée réelle : verrou du réel d'abord, puis admission des mandats, puis budget."""
        ensure_real_trading_unlocked()
        state = self.state(budget_id, now)
        budget = self._budget(budget_id, now)
        return real_loss_budget_refusals(budget, mandates) + entry_refusals(state, new_risk=new_risk)


class _NothingToWriteError(Exception):
    """Interrompt un ajout sans rien écrire (verrou déjà posé ou plafond non atteint)."""
