"""Mandat des faits du registre : le dernier signé, même expiré (décision MANDAT-EXPIRÉ du propriétaire).

Les positions ouvertes sous un mandat restent comptées contre lui après son échéance : le registre virtuel continue
d'être tenu. Aucune entrée ne s'ouvre pour autant : les faits du jugement (``ControlFacts.mandate``) ne portent que le
mandat en vigueur, et ``check_mandate_in_force`` refuse un mandat expiré. Ce module est le seul lecteur de
``last_signed`` hors du registre ; le juge ne l'importe pas.

- Avant la prise d'effet du premier mandat, ou avant son ``valid_from`` : rien (``None``), donc ``MANDATE_MISSING``.
- Registre altéré : l'erreur du registre remonte (échec fermé), jamais ``None``.

Le registre est reçu par sa seule méthode ``last_signed`` (protocole) : le service de contrôle n'importe pas le
module du registre, qui dépend du stockage.

Mandat du registre d'un **compte** (``register_mandate_for_account``) : parmi les derniers mandats signés, celui qui
cite le compte, s'il est le seul. Aucun, ou plusieurs (un changement de mandat pendant lequel l'ancien, expiré, cite
encore le compte), donnent ``None`` : échec fermé, comme ``mandate_for_account`` pour les mandats en vigueur.
Suivre plutôt celui en vigueur serait un choix comptable du propriétaire : il n'est pas fait ici.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from traderia.core.contracts import Mandate
from traderia.observability.logging import get_logger

_log = get_logger(__name__)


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


def register_mandate_for_account(signed: Iterable[_Signed], account_ref: str) -> RegisterMandate | None:
    """``signed`` : le dernier mandat signé de chaque identifiant (même expiré). Le seul qui cite ``account_ref``, avec
    son marqueur d'échéance ; ``None`` s'il n'y en a aucun ou plusieurs. L'avertissement ne nomme que les mandats."""
    citing = [last for last in signed if account_ref in last.document.account_refs]
    if len(citing) > 1:
        _log.warning("register_mandate_ambiguous", mandate_ids=sorted(last.document.mandate_id for last in citing))
        return None
    if not citing:
        return None
    return RegisterMandate(mandate=citing[0].document, expired=citing[0].expired)
