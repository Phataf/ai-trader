"""Appels à facturation incertaine qui restent à rapprocher de la facture du fournisseur.

Après un redémarrage, le journal des appels et le registre des références sont relus : chaque tentative ``UNCERTAIN``
reste rapprochable, par son identifiant de requête s'il est connu, sinon par sa fenêtre (modèle, début, fin). Ce
module ne règle rien : le règlement d'une réservation incertaine passe par une décision signée du propriétaire.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import NoReturn
from uuid import UUID

from traderia.core.contracts.models import ModelCallRecord

from .sinks import ProviderRefReader, RefState


@dataclass(frozen=True, slots=True)
class Reconcilable:
    """Une tentative ``UNCERTAIN`` à rapprocher. L'identifiant n'apparaît ni dans ``repr`` ni dans ``str``."""

    call_id: UUID
    request_id: UUID
    model_ref: str | None
    started_at: datetime
    finished_at: datetime
    reserved_usd: Decimal
    charged_usd: Decimal
    ref_state: RefState
    provider_request_id: str | None = field(default=None, repr=False)

    def __reduce_ex__(self, protocol: object) -> NoReturn:
        raise TypeError(
            "un appel à rapprocher ne se sérialise pas : il se reconstruit depuis le journal et le registre"
        )


def reconcilable(records: Iterable[ModelCallRecord], refs: ProviderRefReader) -> tuple[Reconcilable, ...]:
    """Tentatives ``UNCERTAIN`` du journal, dans son ordre, avec l'état de leur référence."""
    found: list[Reconcilable] = []
    for record in records:
        if record.billing != "UNCERTAIN":
            continue
        state, ref = refs.lookup(record.call_id)
        found.append(
            Reconcilable(
                call_id=record.call_id,
                request_id=record.request_id,
                model_ref=record.model_ref,
                started_at=record.started_at,
                finished_at=record.finished_at,
                reserved_usd=record.reserved_usd,
                charged_usd=record.cost_usd,
                ref_state=state,
                provider_request_id=ref,
            )
        )
    return tuple(found)
