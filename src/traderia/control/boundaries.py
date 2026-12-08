"""Frontières entre les comptes A, B et C (jalon 1.6, incrément 3).

Un compte n'agit que sous le mandat en vigueur qui le cite. Aucun mandat, ou plusieurs mandats en vigueur pour le même
compte (ambiguïté), donnent ``None`` : le Risk Engine refuse alors toute intention (``risk.mandate.in_force``). Le
registre virtuel est propre à chaque compte et à chaque mandat (``risk.ledger.consistency``). Les comptes B et C n'ont
pas de mandat tant que le propriétaire n'en a pas signé : toute intention y est refusée.
"""

from __future__ import annotations

from collections.abc import Iterable

from traderia.core.contracts import Mandate
from traderia.observability.logging import get_logger

_log = get_logger(__name__)


def mandate_for_account(mandates_in_force: Iterable[Mandate], account_ref: str) -> Mandate | None:
    """Le seul mandat en vigueur qui cite ``account_ref`` ; ``None`` s'il n'y en a aucun ou plusieurs (échec fermé)."""
    citing = [mandate for mandate in mandates_in_force if account_ref in mandate.account_refs]
    if len(citing) > 1:
        _log.warning(
            "mandate_for_account_ambiguous",
            account_ref=account_ref,
            mandate_ids=sorted(mandate.mandate_id for mandate in citing),
        )
        return None
    return citing[0] if citing else None
