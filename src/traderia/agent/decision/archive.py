"""Journal durable des décisions : d'abord écrire, ensuite seulement rendre l'intention.

``DecisionArchive.decide`` est le seul chemin : sélection, décision, écriture, puis résultat. Si l'écriture échoue,
l'appelant ne reçoit rien, donc aucune intention n'existe sans trace.

Chaque entrée garde de quoi refaire la décision : faits avec leur provenance, options avec leur preuve, avis, règles,
versions, instants, motifs et abstention. Elle ne contient ni secret, ni solde, ni mandat, ni texte externe : un extrait
est remplacé par son empreinte, et les textes de l'avis aussi dès qu'un extrait a été montré, car ils pourraient le
recopier dans un journal que l'on ne peut pas effacer.

Identifiants déterministes (demande du propriétaire du 2026-12-14) : ``uuid5`` de l'empreinte des entrées. Reprendre le
même calcul après un arrêt rend la même décision et la même intention, sans doublon. En revanche, un **second avis** sur
le même instantané est refusé : on ne redemande pas jusqu'à obtenir la réponse voulue. Un appelant interrompu entre
l'écriture et le retour retrouve sa décision par ``recover``, sans la recalculer.

Une intention échue n'est jamais rendue, ni au premier passage ni à la reprise : ``ExpiredIntentError``. Sa trace reste.

Le support est injecté et n'a que deux opérations, lire et ajouter. ``storage.chained_log.ChainedLog`` (fichier) le
fournit aujourd'hui ; sa version PostgreSQL demande une table, donc une migration et un accord distinct.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final, Protocol
from uuid import UUID, uuid5

from pydantic import ValidationError
from pydantic_core import to_jsonable_python

from traderia.core.contracts.decisions import AgentDecision, ModelUse
from traderia.core.contracts.orders import TradeIntent
from traderia.core.ports import Clock
from traderia.core.signing import canonical_json, sha256_hex

from .journal import DecisionContext, DecisionRecord, JournalError, record
from .opinion import ExpertOpinion, OpinionOutcome
from .options import Dossier
from .selection import SelectionRules, select

DECISION_NAMESPACE: Final = UUID("5b0d1c0e-6f5f-5d0b-9d5e-0c2f5a1b7e34")  # fixe : le changer change les identifiants
ENTRY_KIND: Final = "traderia.agent.decision.v1"


class StoredRecord(Protocol):
    @property
    def body(self) -> Mapping[str, Any]: ...


class AppendOnlyStream(Protocol):
    def read(self) -> Sequence[StoredRecord]: ...

    def append(self, build: Callable[[Sequence[StoredRecord]], Mapping[str, Any]]) -> StoredRecord: ...


@dataclass(frozen=True, slots=True)
class DecisionRequest:
    """Ce qui situe une décision, hors du dossier et des règles."""

    experiment_id: str
    account_ref: str
    prompt_version: str
    decided_at: datetime
    opinion_delay: timedelta
    replay: bool = False
    models: tuple[ModelUse, ...] = ()


@dataclass(frozen=True, slots=True)
class ArchivedEntry:
    record: DecisionRecord
    inputs: Mapping[str, Any]
    recorded_at: datetime


class ExpiredIntentError(JournalError):
    """La décision est écrite, mais son intention est échue : elle ne sera jamais émise."""


class _AlreadyRecorded(Exception):  # noqa: N818 - sortie normale d'une reprise, pas une erreur
    def __init__(self, entry: ArchivedEntry) -> None:
        super().__init__()
        self.entry = entry


class DecisionArchive:
    def __init__(self, stream: AppendOnlyStream, clock: Clock) -> None:
        self._stream = stream
        self._clock = clock

    def decide(
        self, dossier: Dossier, outcome: OpinionOutcome, rules: SelectionRules, request: DecisionRequest
    ) -> DecisionRecord:
        """Décide, écrit, puis rend la décision. Reprise à l'identique : la même, sans seconde écriture."""
        kept = _without_external_text(dossier, outcome)
        inputs = _inputs(dossier, kept, rules, request)
        decision_id, intent_id = _identifiers(inputs)
        selection = select(dossier, kept, rules, decided_at=request.decided_at, opinion_delay=request.opinion_delay)
        context = DecisionContext(
            decision_id=decision_id,
            intent_id=intent_id,
            experiment_id=request.experiment_id,
            account_ref=request.account_ref,
            prompt_version=request.prompt_version,
            decided_at=request.decided_at,
            replay=request.replay,
            models=request.models,
        )
        result = record(dossier, kept, selection, rules, context)
        recorded_at = self._clock.now()
        if recorded_at < request.decided_at:
            raise JournalError("horloge antérieure à la décision : écriture refusée")
        content = {
            "kind": ENTRY_KIND,
            "inputs": inputs,
            "reasons": [r.value for r in selection.reasons],
            "decision": result.decision.model_dump(mode="json"),
            "intent": None if result.intent is None else result.intent.model_dump(mode="json"),
        }

        def build(records: Sequence[StoredRecord]) -> Mapping[str, Any]:
            for entry in (_read(r.body) for r in records):
                if entry.record.decision.decision_id == decision_id:
                    if entry.record != result:
                        raise JournalError("une décision ne se réécrit pas")
                    raise _AlreadyRecorded(entry)
                if _question(entry.inputs) == _question(inputs):
                    raise JournalError("cet instantané a déjà été jugé : pas de second avis")
            return content | {"digest": _digest(content), "recorded_at": recorded_at.isoformat()}

        try:
            self._stream.append(build)
        except _AlreadyRecorded as again:
            return self._released(again.entry.record, again.entry.recorded_at)
        return self._released(result, recorded_at)

    def recover(
        self, *, account_ref: str, experiment_id: str, snapshot_sha256: str, replay: bool = False
    ) -> DecisionRecord | None:
        """Décision déjà écrite pour cet instantané, ou ``None``. Après un arrêt, l'appelant l'appelle **avant** de
        consulter un modèle ou de décider."""
        wanted = (account_ref, experiment_id, replay, snapshot_sha256)
        found = next((e for e in self.entries() if _question(e.inputs) == wanted), None)
        return None if found is None else self._released(found.record, found.recorded_at)

    def _released(self, decided: DecisionRecord, recorded_at: datetime) -> DecisionRecord:
        now = self._clock.now()
        if now < recorded_at:  # une horloge qui a reculé ferait passer une intention échue pour valable
            raise JournalError("horloge antérieure à l'écriture : décision non rendue")
        if decided.intent is not None and now >= decided.intent.expires_at:
            raise ExpiredIntentError(f"intention échue, jamais émise : décision {decided.decision.decision_id}")
        return decided

    def entries(self) -> tuple[ArchivedEntry, ...]:
        """Relit et revérifie chaque entrée : empreinte, identifiants et contrats."""
        return tuple(_read(r.body) for r in self._stream.read())


def _without_external_text(dossier: Dossier, outcome: OpinionOutcome) -> OpinionOutcome:
    if not dossier.excerpts or not isinstance(outcome, ExpertOpinion):
        return outcome
    return outcome.model_copy(
        update={
            "options": tuple(o.model_copy(update={"reason": _mark(o.reason)}) for o in outcome.options),
            "uncertainties": tuple(_mark(u) for u in outcome.uncertainties),
        }
    )


def _mark(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()


def _inputs(
    dossier: Dossier, outcome: OpinionOutcome, rules: SelectionRules, request: DecisionRequest
) -> dict[str, Any]:
    snapshot = dossier.snapshot
    plain: dict[str, Any] = to_jsonable_python(
        {
            "request": request,
            "snapshot": {
                "snapshot_id": snapshot.snapshot_id,
                "sha256": snapshot.content_sha256(),
                "as_of": snapshot.as_of,
                "facts": snapshot.facts,
            },
            "options": dossier.options,
            "excerpts": [{"source_ref": e.source_ref, "text": _mark(e.text)} for e in dossier.excerpts],
            "opinion": outcome,
            "rules": rules,
        }
    )
    return plain


def _identifiers(inputs: Mapping[str, Any]) -> tuple[UUID, UUID]:
    decision_id = uuid5(DECISION_NAMESPACE, f"{ENTRY_KIND}|{sha256_hex(canonical_json(dict(inputs)))}")
    return decision_id, uuid5(DECISION_NAMESPACE, f"{decision_id}|intent")


def _question(inputs: Mapping[str, Any]) -> tuple[Any, ...]:
    request = inputs["request"]
    return request["account_ref"], request["experiment_id"], request["replay"], inputs["snapshot"]["sha256"]


def _digest(content: Mapping[str, Any]) -> str:
    return sha256_hex(canonical_json(dict(content)))


def _read(body: Mapping[str, Any]) -> ArchivedEntry:
    try:
        content = {k: body[k] for k in ("kind", "inputs", "reasons", "decision", "intent")}
        if body["kind"] != ENTRY_KIND or body["digest"] != _digest(content) or len(body) != len(content) + 2:
            raise JournalError("entrée du journal non conforme")
        decision = AgentDecision.model_validate(body["decision"])
        intent = None if body["intent"] is None else TradeIntent.model_validate(body["intent"])
        expected = _identifiers(body["inputs"])
        found = (decision.decision_id, expected[1] if intent is None else intent.intent_id)
        if found != expected or decision.intent_ids != (() if intent is None else (intent.intent_id,)):
            raise JournalError("identifiants différents de ceux des entrées")
        recorded_at = datetime.fromisoformat(body["recorded_at"])
    except (KeyError, TypeError, ValidationError) as exc:
        raise JournalError("entrée du journal illisible") from exc
    return ArchivedEntry(DecisionRecord(decision, intent), body["inputs"], recorded_at)
