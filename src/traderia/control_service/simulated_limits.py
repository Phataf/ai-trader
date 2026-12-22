"""Limites du registre **touchées** pendant une session simulée, levées depuis ou non.

``register_limits`` dit ce qui refuse une entrée à la fin. Ici, les cinq mêmes règles sont relues sur toute la session,
à partir de la base seule. Deux sources, jugées par les mêmes fonctions que le reste du service :

- **les états du registre**, chacun à son instant, par la version du mandat qu'il porte. ``marks`` fait écrire un état
  dès qu'une règle commence ou cesse de refuser, sans attendre la réécriture périodique ;
- **les transactions**, chacune à son instant, pour les trades du jour et la pause après pertes. Deux fermetures, ou une
  ouverture et minuit, peuvent tomber entre deux états.

Une entrée n'est jugée que sur un état calculé, et cet état s'écrit : tout refus d'une de ces règles est donc dans la
base. Un doute rend la liste inconnue, jamais partielle : passage sans mise à jour du registre (noté par l'appelant),
silence de plus de ``LONGEST_SILENCE``, pièce absente ou contradictoire. Une session coupée est toujours dans le
doute : son dernier passage a pu voir une limite sans rien écrire.

Limite. Le plancher de capital, le budget de perte et le risque ouvert suivent le prix : ils se jugent une fois par
passage. Un prix arrivé et reparti entre deux passages n'est vu ni ici, ni par le registre, ni par aucun refus.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from itertools import pairwise
from typing import Final
from uuid import UUID

from traderia.control_service.refresh import MAX_REWRITE_SECONDS
from traderia.control_service.simulated_session import REGISTER_RULES, limits_of_register, register_limits
from traderia.core.contracts import DealRecord, LedgerEntry, Mandate, MandateLedgerState
from traderia.cycles.deals import AccountKey, DealBook, DealLedgerError, read_deals, trades_today
from traderia.cycles.ledger_view import consecutive_losses
from traderia.observability.logging import get_logger

_log = get_logger(__name__)
LONGEST_SILENCE: Final = timedelta(seconds=2 * MAX_REWRITE_SECONDS)
"""Entre deux états gardés. Un registre suivi en écrit un par minute au moins ; au-delà, personne ne regardait."""


class LimitsUnknownError(ValueError):
    """La base ne permet pas de dire quelles limites ont été touchées. Jamais « aucune »."""


def marks(mandate: Mandate, state: MandateLedgerState) -> tuple[int, tuple[str, ...]]:
    """Règles qui refusent une entrée dans cet état, et sa version du mandat. Une série de pertes atteinte y compte sans
    l'heure de la dernière : la pause se date ensuite."""
    return state.mandate_version, register_limits(ledger=state, mandate=mandate, last_loss_at=None, now=state.as_of)


def limits_touched(
    *,
    mandates: Mapping[int, Mandate],
    states: Sequence[MandateLedgerState],
    entries: Sequence[LedgerEntry],
    deals: Sequence[DealRecord],
    owners: Mapping[UUID, str],
) -> tuple[str, ...]:
    """Règles qui ont refusé une entrée à un moment de la session. ``mandates`` : le mandat du compte, par version.
    ``LimitsUnknownError`` si une pièce manque ou en contredit une autre."""
    if not states or not entries:
        raise LimitsUnknownError("registre sans état ou sans écriture")
    if not {entry.deal_ticket for entry in entries} <= {None, *(deal.deal_ticket for deal in deals)}:
        raise LimitsUnknownError("une écriture cite une transaction absente")
    if any(after.as_of - before.as_of > LONGEST_SILENCE for before, after in pairwise(states)):
        raise LimitsUnknownError("registre resté trop longtemps sans état")
    found: set[str] = set()

    def judge(state: MandateLedgerState, known: Sequence[LedgerEntry], now: datetime) -> None:
        mandate = mandates.get(state.mandate_version)
        if mandate is None:
            raise LimitsUnknownError("version du mandat absente")
        found.update(limits_of_register(ledger=state, mandate=mandate, entries=known, now=now))

    for state in states:
        judge(state, entries[: state.ledger_head_seq + 1], state.as_of)
    for at in sorted({deal.executed_at for deal in deals}):
        book = _book(states[0], entries[0].effective_at, deals, owners, at)
        known = [entry for entry in entries if entry.effective_at <= at]
        counted = {
            "trades_today": trades_today(book, as_of=at),
            "consecutive_losses": consecutive_losses(known, book.open_trades),
        }
        judge(_state_at(states, at).model_copy(update=counted), known, at)
    return tuple(rule for rule in REGISTER_RULES if rule in found)


def _book(
    state: MandateLedgerState,
    opened_at: datetime,
    deals: Sequence[DealRecord],
    owners: Mapping[UUID, str],
    at: datetime,
) -> DealBook:
    """Transactions connues à cet instant."""
    first = deals[0]
    try:
        return read_deals(
            [deal for deal in deals if deal.executed_at <= at],
            account=AccountKey(state.account_ref, first.login, first.server, first.currency),
            mandate_id=state.mandate_id,
            owners=owners,
            opened_at=opened_at,
            as_of=at,
        )
    except DealLedgerError as error:
        raise LimitsUnknownError("transactions illisibles") from error


def _state_at(states: Sequence[MandateLedgerState], at: datetime) -> MandateLedgerState:
    return next((state for state in reversed(states) if state.as_of <= at), states[0])


def read_touched(read: Callable[[], tuple[str, ...]], account_ref: str) -> tuple[str, ...] | None:
    """``None`` si la lecture échoue, quelle que soit la panne : cette liste n'empêche jamais une fin de s'écrire."""
    try:
        return read()
    except Exception as error:  # journalisée par son seul type
        _log.error("simulated_session.limits_touched_unread", account_ref=account_ref, error_type=type(error).__name__)
        return None


__all__ = ["LimitsUnknownError", "limits_touched", "marks", "read_touched"]
