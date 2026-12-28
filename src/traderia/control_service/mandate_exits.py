"""Fermetures que le mandat exige sur un compte : week-end interdit et durée maximale de détention.

Aucune règle n'est écrite ici. ``weekend_close_reason`` et ``holding_expired`` (``control.risk.rules``) disent si une
position doit être fermée ; ce module les applique aux positions lues et inscrit chaque ticket au carnet des sorties,
sous le motif ``HOLDING_RULE``. Il n'émet et n'envoie rien.

- **Mandat** : le dernier signé qui cite le compte, **même expiré**. Ses règles de sortie s'appliquent encore à une
  position ouverte, en simulation comme sur XM (ADR 0058, question 3) ; il n'ouvre plus rien.
- **Aucun mandat**, plusieurs qui citent le compte, ou registre illisible : rien n'est décidé. Une valeur par défaut
  serait une règle nouvelle. Alerte critique avec les tickets, et échec de l'étape.
- **Position d'un autre programme** (``magic`` différent, par exemple ouverte à la main) : jamais décidée, alerte
  critique, échec de l'étape. Le programme ne ferme que ce qu'il a ouvert.
- **Heure d'ouverture refusée** (``opened_at`` à ``None``) : la durée maximale ne se devine pas. Si le mandat en fixe
  une, alerte critique avec les tickets, et échec de l'étape. Les règles qui ne lisent pas cette heure s'appliquent.
- **Une seule inscription** : une sortie déjà portée par le carnet sous ce motif n'est ni réécrite, ni redite. Elle
  reste due jusqu'à la preuve d'absence, même le lundi ou sous un nouveau mandat.
- **Non écrite n'est pas indécise.** ``judge`` les sépare : sur XM, une sortie absente du carnet empêche de dire les
  sorties examinées ; un mandat illisible, une heure refusée ou une position étrangère ferment seulement les entrées.
  ``decide`` garde les deux pour un échec.
- ``ExitRecovery.exit_decided`` ne lève jamais. Le carnet est donc relu après elle : un motif absent est un échec, et le
  passage suivant recommence.

``max_holding_days: 0`` se lit à la lettre : la position est due dès son ouverture. ``None`` renvoie à la règle de la
stratégie, que personne n'applique encore.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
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


class Undecided(StrEnum):
    FOREIGN_POSITION = "FOREIGN_POSITION"
    NO_MANDATE = "NO_MANDATE"  # aucun, plusieurs, ou registre illisible
    HOLDING_UNKNOWN = "HOLDING_UNKNOWN"  # heure d'ouverture refusée, alors que le mandat fixe une durée


@dataclass(frozen=True, slots=True, kw_only=True)
class MandateFindings:
    unwritten: tuple[int, ...] = ()  # tickets à fermer que le carnet ne porte pas
    undecided: frozenset[Undecided] = frozenset()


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
        found = self.judge(positions, server_offset_seconds=server_offset_seconds)
        return not found.unwritten and not found.undecided

    def judge(self, positions: Iterable[HeldPosition], *, server_offset_seconds: int | None) -> MandateFindings:
        """Les mêmes règles et la même inscription que ``decide``."""
        read = tuple(positions)
        ours = tuple(position for position in read if position.magic == self._magic)
        foreign = [position.position_ticket for position in read if position.magic != self._magic]
        if foreign:
            _log.critical("mandate_exits.foreign_position", account_ref=self._ref, position_tickets=foreign)
        doubts = frozenset({Undecided.FOREIGN_POSITION} if foreign else ())
        if not ours:
            return MandateFindings(undecided=doubts)
        mandate = self._mandate()
        if mandate is None:
            tickets = [position.position_ticket for position in ours]
            _log.critical("mandate_exits.no_mandate", account_ref=self._ref, position_tickets=tickets)
            return MandateFindings(undecided=doubts | {Undecided.NO_MANDATE})
        unwritten, unknown = self._apply(ours, mandate, server_offset_seconds)
        return MandateFindings(
            unwritten=tuple(unwritten), undecided=doubts | {Undecided.HOLDING_UNKNOWN} if unknown else doubts
        )

    def _apply(
        self, ours: tuple[HeldPosition, ...], mandate: Mandate, server_offset_seconds: int | None
    ) -> tuple[list[int], list[int]]:
        """Tickets à fermer que le carnet ne porte pas, et tickets dont la durée ne se juge pas."""
        now, holding = self._clock.now(), mandate.holding
        weekend = weekend_close_reason(
            now=now, holding=holding, settings=self._settings, server_offset_seconds=server_offset_seconds
        )
        written: list[int] = []
        unwritten: list[int] = []
        unknown: list[int] = []
        reasons: set[str] = set()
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
                unwritten.append(ticket)
        if written:
            _log.warning("mandate_exits.decided", account_ref=self._ref, position_tickets=written, why=sorted(reasons))
        if unknown:
            _log.critical("mandate_exits.holding_unknown", account_ref=self._ref, position_tickets=unknown)
        return unwritten, unknown

    def _noted(self, ticket: int) -> bool:
        book = self._recovery.book
        if book is None or book.due_since(self._ref, ticket) is None:
            return False
        return _RULE in book.reasons(self._ref, ticket)


__all__ = ["HeldPosition", "MandateExits", "MandateFindings", "Undecided"]
