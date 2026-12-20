"""Mandat des faits du registre : le dernier signé, même expiré (décision MANDAT-EXPIRÉ du propriétaire).

Les positions ouvertes sous un mandat restent comptées contre lui après son échéance : le registre virtuel continue
d'être tenu. Aucune entrée ne s'ouvre pour autant : les faits du jugement (``ControlFacts.mandate``) ne portent que le
mandat en vigueur, et ``check_mandate_in_force`` refuse un mandat expiré. Ce module est le seul lecteur de
``last_signed`` hors du registre ; le juge ne l'importe pas.

- Avant la prise d'effet du premier mandat, ou avant son ``valid_from`` : rien (``None``), donc ``MANDATE_MISSING``.
- Registre altéré : l'erreur du registre remonte (échec fermé), jamais ``None``.

Le registre est reçu par sa seule méthode ``last_signed`` (protocole) : le service de contrôle n'importe pas le
module du registre, qui dépend du stockage.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from traderia.core.contracts import Mandate


class _Signed(Protocol):
    @property
    def document(self) -> Mandate: ...

    @property
    def expired(self) -> bool: ...


class SignedMandates(Protocol):
    def last_signed(self, doc_id: str, now: datetime) -> _Signed | None: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class RegisterMandate:
    mandate: Mandate
    expired: bool


def register_mandate(registry: SignedMandates, mandate_id: str, now: datetime) -> RegisterMandate | None:
    """Mandat sur lequel le registre d'un compte se tient à ``now`` : le dernier signé ayant pris effet, même
    expiré, marqué comme tel. ``None`` avant toute prise d'effet ; une erreur du registre remonte."""
    last = registry.last_signed(mandate_id, now)
    if last is None:
        return None
    return RegisterMandate(mandate=last.document, expired=last.expired)
