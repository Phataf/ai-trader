"""De la sélection à l'intention, puis au journal des raisons. Rien n'est envoyé : ni courtier, ni contrôle, ni réseau.

Une intention n'est pas un ordre. Elle porte un stop obligatoire et aucune taille souhaitée ; le Risk Engine, puis le
Compliance Engine, la jugent sans connaître l'avis. Le journal est en ajout seul : une décision ne se réécrit pas.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Final
from uuid import UUID

from traderia.agent.intelligence.identity import canonical_bytes
from traderia.core.contracts.decisions import AgentDecision, ModelUse
from traderia.core.contracts.enums import Approach, DataOrigin, OrderType, TradingMode
from traderia.core.contracts.lab import weakest_origin
from traderia.core.contracts.orders import TradeIntent

from .opinion import ExpertOpinion, OpinionOutcome
from .options import Dossier
from .selection import Selection, SelectionRules

INTENT_LIFETIME: Final = timedelta(minutes=2)


class JournalError(ValueError):
    """Écriture refusée : décision déjà présente ou incohérente avec son intention."""


@dataclass(frozen=True, slots=True)
class DecisionContext:
    decision_id: UUID
    intent_id: UUID
    experiment_id: str
    account_ref: str
    prompt_version: str
    decided_at: datetime
    replay: bool = False  # rejeu : l'instant simulé est cité dans la décision
    models: tuple[ModelUse, ...] = ()


@dataclass(frozen=True, slots=True)
class DecisionRecord:
    decision: AgentDecision
    intent: TradeIntent | None


def rules_sha256(rules: SelectionRules) -> str:
    content = {k: str(v) if isinstance(v, timedelta) else v for k, v in asdict(rules).items()}
    return hashlib.sha256(canonical_bytes(content)).hexdigest()


def record(
    dossier: Dossier, outcome: OpinionOutcome, selection: Selection, rules: SelectionRules, context: DecisionContext
) -> DecisionRecord:
    origins = {*dossier.snapshot.input_origins, *(o.evidence_origin for o in dossier.options)}
    intent = _intent(dossier, selection, context, weakest_origin(origins))
    opinion = outcome if isinstance(outcome, ExpertOpinion) else None
    action = "OPEN" if intent is not None else ("ESCALATE" if selection.escalate else "ABSTAIN")
    why = "option retenue" if intent is not None else ", ".join(r.value for r in selection.reasons)
    decision = AgentDecision(
        decision_id=context.decision_id,
        decided_at=context.decided_at,
        approach=Approach.HYBRID,
        experiment_id=context.experiment_id,
        account_ref=context.account_ref,
        mode=TradingMode.DEMO,  # aucun autre mode n'est proposé ici (ADR 0006)
        action=action,
        as_of=dossier.snapshot.as_of if context.replay else None,
        snapshot_id=dossier.snapshot.snapshot_id,
        snapshot_sha256=dossier.snapshot.content_sha256(),
        regime_state_ids=dossier.snapshot.regime_state_ids,
        knowledge_refs=dossier.snapshot.knowledge_refs,
        options=selection.considered,
        intent_ids=() if intent is None else (intent.intent_id,),
        uncertainties=() if opinion is None else opinion.uncertainties,
        rationale=f"règles {rules.version} : {why}",
        escalation_reason="l'expert demande une intervention humaine" if action == "ESCALATE" else "",
        models=context.models,
        prompt_version=context.prompt_version,
        config_sha256=rules_sha256(rules),
        input_origins=tuple(sorted(origins)),
    )
    return DecisionRecord(decision, intent)


def _intent(dossier: Dossier, selection: Selection, context: DecisionContext, origin: DataOrigin) -> TradeIntent | None:
    option = selection.chosen
    if option is None:
        return None
    return TradeIntent(
        intent_id=context.intent_id,
        created_at=context.decided_at,
        expires_at=context.decided_at + INTENT_LIFETIME,
        account_ref=context.account_ref,
        mode=TradingMode.DEMO,
        symbol=option.symbol,
        side=option.side,
        order_type=OrderType.MARKET,
        stop_loss=option.stop_loss,
        take_profit=option.take_profit,
        requested_risk_fraction=None,  # aucun souhait de taille : le Risk Engine décide seul
        source=option.strategy,
        rationale=f"décision {context.decision_id}, option {option.option_id}",
        evidence_refs=(f"snapshot:{dossier.snapshot.snapshot_id}",),
        estimated_win_probability=selection.probability,
        data_origin=origin,
    )


class DecisionJournal:
    """Journal en mémoire, en ajout seul. Sa version durable demandera une migration, donc un accord distinct."""

    def __init__(self) -> None:
        self._records: dict[UUID, DecisionRecord] = {}

    def append(self, entry: DecisionRecord) -> None:
        decision, intent = entry.decision, entry.intent
        if decision.decision_id in self._records:
            raise JournalError("une décision ne se réécrit pas")
        if decision.intent_ids != (() if intent is None else (intent.intent_id,)):
            raise JournalError("la décision et l'intention ne correspondent pas")
        if intent is not None and any(intent.intent_id in r.decision.intent_ids for r in self._records.values()):
            raise JournalError("intention déjà citée par une autre décision")
        self._records[decision.decision_id] = entry

    def records(self) -> Sequence[DecisionRecord]:
        return tuple(self._records.values())
