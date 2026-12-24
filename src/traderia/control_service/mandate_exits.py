"""Fermetures que le mandat exige sur un compte **simulé** : week-end interdit et durée maximale de détention.

Aucune règle n'est écrite ici. ``weekend_close_reason`` et ``holding_expired`` (``control.risk.rules``) disent si une
position doit être fermée ; ce module les applique aux positions lues et inscrit chaque ticket au carnet des sorties,
sous le motif ``HOLDING_RULE``. Il n'émet et n'envoie rien.

- **Mandat** : le dernier signé qui cite le compte, **même expiré**. La décision MANDAT-EXPIRÉ du propriétaire ne couvre
  que la comptabilité : le registre continue d'être tenu sous ce mandat. Fermer selon ses règles est une lecture admise
  **pour la simulation seulement** ; pour XM, la question est ouverte et revient au propriétaire.
- **Aucun mandat**, plusieurs qui citent le compte, ou registre illisible : rien n'est décidé. Une valeur par défaut
  serait une règle nouvelle. Alerte critique avec les tickets, et échec de l'étape.
- **Position d'un autre programme** (``magic`` différent, par exemple ouverte à la main) : jamais décidée, alerte
  critique, échec de l'étape. Le programme ne ferme que ce qu'il a ouvert.
- **Heure d'ouverture refusée** (``opened_at`` à ``None``) : la durée maximale ne se devine pas. Si le mandat en fixe
  une, alerte critique avec les tickets, et échec de l'étape. Les règles qui ne lisent pas cette heure s'appliquent.
- **Une seule inscription** : une sortie déjà portée par le carnet sous ce motif n'est ni réécrite, ni redite. Elle
  reste due jusqu'à la preuve d'absence, même le lundi ou sous un nouveau mandat.
- ``ExitRecovery.exit_decided`` ne lève jamais. Le carnet est donc relu après elle : un motif absent est un échec, et le
  passage suivant recommence.

``max_holding_days: 0`` se lit à la lettre : la position est due dès son ouverture. ``None`` renvoie à la règle de la
stratégie, que personne n'applique encore.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Protocol

from traderia.control.risk.rules import RiskSettings, holding_expired, weekend_close_reason
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.core.contracts import Mandate
from traderia.core.contracts.enums import ManagementReason
from traderia.core.ports import Clock
from traderia.observability.logging import get_logger

_log = get_logger(__name__)
_RULE = ManagementReason.HOLDING_RULE


class HeldPosition(Protocol):
    """Ce qu'une sortie lit d'une position ; ``PositionState`` convient."""

    @property
    def position_ticket(self) -> int: ...

    @property
    def magic(self) -> int: ...

    @property
    def opened_at(self) -> datetime | None:
        """``None`` : heure du serveur refusée."""
        ...


class MandateExits:
    def __init__(
        self,
        recovery: ExitRecovery,
        *,
        account_ref: str,
        magic: int,
        mandate: Callable[[], Mandate | None],
        settings: RiskSettings,
        clock: Clock,
    ) -> None:
        """``mandate`` rend ``None`` si aucun mandat ne se dégage ou si le registre est illisible ; lever est un
        défaut."""
        self._recovery = recovery
        self._ref = account_ref
        self._magic = magic
        self._mandate = mandate
        self._settings = settings
        self._clock = clock

    def decide(self, positions: Iterable[HeldPosition], *, server_offset_seconds: int | None) -> bool:
        """``positions`` : la lecture complète de ce passage. ``False`` : quelque chose n'a pas pu être décidé."""
        read = tuple(positions)
        ours = tuple(position for position in read if position.magic == self._magic)
        foreign = [position.position_ticket for position in read if position.magic != self._magic]
        if foreign:
            _log.critical("mandate_exits.foreign_position", account_ref=self._ref, position_tickets=foreign)
        if not ours:
            return not foreign
        mandate = self._mandate()
        if mandate is None:
            tickets = [position.position_ticket for position in ours]
            _log.critical("mandate_exits.no_mandate", account_ref=self._ref, position_tickets=tickets)
            return False
        return self._apply(ours, mandate, server_offset_seconds) and not foreign

    def _apply(self, ours: tuple[HeldPosition, ...], mandate: Mandate, server_offset_seconds: int | None) -> bool:
        now, holding = self._clock.now(), mandate.holding
        weekend = weekend_close_reason(
            now=now, holding=holding, settings=self._settings, server_offset_seconds=server_offset_seconds
        )
        written: list[int] = []
        unknown: list[int] = []
        reasons: set[str] = set()
        done = True
        for position in ours:
            ticket, opened_at = position.position_ticket, position.opened_at
            why = {weekend} if weekend is not None else set()
            if opened_at is not None and holding_expired(opened_at=opened_at, now=now, holding=holding):
                why.add(f"détention de {holding.max_holding_days} jours atteinte")
            if self._noted(ticket):
                continue
            if not why:
                if opened_at is None and holding.max_holding_days is not None:
                    unknown.append(ticket)
                continue
            self._recovery.exit_decided(self._ref, ticket, _RULE)
            if self._noted(ticket):
                written.append(ticket)
                reasons |= why
            else:
                done = False
        if written:
            _log.warning("mandate_exits.decided", account_ref=self._ref, position_tickets=written, why=sorted(reasons))
        if unknown:
            _log.critical("mandate_exits.holding_unknown", account_ref=self._ref, position_tickets=unknown)
        return done and not unknown

    def _noted(self, ticket: int) -> bool:
        book = self._recovery.book
        if book is None or book.due_since(self._ref, ticket) is None:
            return False
        return _RULE in book.reasons(self._ref, ticket)


__all__ = ["HeldPosition", "MandateExits"]
