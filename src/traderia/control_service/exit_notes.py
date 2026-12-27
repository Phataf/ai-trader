"""Inscrire des sorties au carnet, et savoir lesquelles y sont vraiment.

``ExitRecovery.exit_decided`` ne lève jamais : le carnet est donc relu après elle. Une sortie déjà portée sous ce motif
n'est ni réécrite, ni redite. Elle reste due jusqu'à la preuve que sa position a disparu, même si sa cause a cessé.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from traderia.control_service.exit_recovery import ExitRecovery
from traderia.core.contracts.enums import ManagementReason


@dataclass(frozen=True, slots=True, kw_only=True)
class Noted:
    written: tuple[int, ...]  # inscrites à cet appel
    missed: tuple[int, ...]  # le carnet ne les a pas : à refaire au passage suivant


def note(recovery: ExitRecovery, account_ref: str, tickets: Iterable[int], reason: ManagementReason) -> Noted:
    new = [ticket for ticket in tickets if not is_noted(recovery, account_ref, ticket, reason)]
    for ticket in new:
        recovery.exit_decided(account_ref, ticket, reason)
    written = tuple(ticket for ticket in new if is_noted(recovery, account_ref, ticket, reason))
    return Noted(written=written, missed=tuple(ticket for ticket in new if ticket not in written))


def is_noted(recovery: ExitRecovery, account_ref: str, ticket: int, reason: ManagementReason) -> bool:
    book = recovery.book
    if book is None or book.due_since(account_ref, ticket) is None:
        return False
    return reason in book.reasons(account_ref, ticket)


__all__ = ["Noted", "is_noted", "note"]
