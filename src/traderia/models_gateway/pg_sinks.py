"""Journal des appels et des coûts d'IA sur PostgreSQL (tables de la migration 0008), sous le rôle ``tia_models``.

- Écrit : les colonnes de la table, puis le contrat en JSON canonique avec son empreinte. ``ModelCallRecord`` ne porte
  que des métadonnées et des empreintes : ni consigne, ni réponse, ni clé, ni identifiant de requête du fournisseur.
- Ajout seul, jamais réécrit. ``recorded_at`` vient de la base.
- Un appel réécrit à l'identique est sans effet ; un autre contenu sous la même clé est une erreur. Le rôle ne lit pas
  ``tia.costs`` : tout coût déjà présent est signalé, faute de pouvoir le comparer.
- Un échec d'écriture remonte à l'appelant : une dépense ne manque jamais au journal sans bruit. Le grand livre des
  budgets, écrit avant, reste le montant qui fait foi.

Les réponses enregistrées (``ResponseArchive``) et les références du fournisseur n'ont pas de table : rien ici ne les
écrit.
"""

from __future__ import annotations

import hashlib
from typing import Any, Final

from sqlalchemy import Engine, text

from traderia.core.contracts.base import ContractModel
from traderia.core.contracts.models import ModelCallRecord
from traderia.core.contracts.portfolio import CostEntry
from traderia.core.signing import canonical_json

_INSERT_CALL: Final = text(
    "INSERT INTO tia.model_calls (call_id, request_id, attempt, role, model_ref, status, billing, experiment_id, "
    "lab_experiment_id, shadow, started_at, finished_at, reserved_usd, cost_usd, data_origin, payload, "
    "payload_sha256) VALUES (:call_id, :request_id, :attempt, :role, :model_ref, :status, :billing, :experiment_id, "
    ":lab_experiment_id, :shadow, :started_at, :finished_at, :reserved_usd, :cost_usd, :data_origin, :payload, "
    ":payload_sha256) ON CONFLICT DO NOTHING"
)
_SELECT_CALL: Final = text("SELECT payload_sha256 FROM tia.model_calls WHERE call_id = :call_id")
_INSERT_COST: Final = text(
    "INSERT INTO tia.costs (cost_id, scope, experiment_id, category, period_start, period_end, amount_usd, payload, "
    "payload_sha256, lab_experiment_id, model_call_id) VALUES (:cost_id, :scope, :experiment_id, :category, "
    ":period_start, :period_end, :amount_usd, :payload, :payload_sha256, :lab_experiment_id, :model_call_id) "
    "ON CONFLICT DO NOTHING"
)


class SinkConflictError(RuntimeError):
    """Une clé du journal porte déjà un contenu : rien n'est écrasé. Le message ne cite aucune valeur."""


def _payload(model: ContractModel) -> dict[str, Any]:
    raw = canonical_json(model)
    return {"payload": raw.decode("utf-8"), "payload_sha256": hashlib.sha256(raw).hexdigest()}


class PostgresCallSink:
    """``CallSink`` durable : une ligne par tentative."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine  # connecté sous le rôle tia_models

    def record_call(self, record: ModelCallRecord) -> None:
        values = {
            "call_id": record.call_id,
            "request_id": record.request_id,
            "attempt": record.attempt,
            "role": record.role,
            "model_ref": record.model_ref,
            "status": record.status,
            "billing": record.billing,
            "experiment_id": record.experiment_id,
            "lab_experiment_id": record.lab_experiment_id,
            "shadow": record.shadow,
            "started_at": record.started_at,
            "finished_at": record.finished_at,
            "reserved_usd": record.reserved_usd,
            "cost_usd": record.cost_usd,
            "data_origin": record.data_origin.value,
        } | _payload(record)
        with self._engine.begin() as connection:
            if connection.execute(_INSERT_CALL, values).rowcount:
                return
            stored = connection.execute(_SELECT_CALL, {"call_id": record.call_id}).scalar_one_or_none()
        if stored != values["payload_sha256"]:
            raise SinkConflictError("journal des appels : clé déjà enregistrée avec un autre contenu")


class PostgresCostSink:
    """``CostSink`` durable : une ligne de coût par tentative facturée ou à facturation incertaine."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine  # connecté sous le rôle tia_models

    def record_cost(self, entry: CostEntry) -> None:
        values = {
            "cost_id": entry.cost_id,
            "scope": entry.scope.value,
            "experiment_id": entry.experiment_id,
            "category": entry.category.value,
            "period_start": entry.period_start,
            "period_end": entry.period_end,
            "amount_usd": entry.amount_usd,
            "lab_experiment_id": entry.lab_experiment_id,
            "model_call_id": entry.model_call_id,
        } | _payload(entry)
        with self._engine.begin() as connection:
            if connection.execute(_INSERT_COST, values).rowcount:
                return
        raise SinkConflictError("journal des coûts : cette clé est déjà enregistrée")
