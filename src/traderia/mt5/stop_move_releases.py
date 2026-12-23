"""Levée d'un déplacement de stop sans issue dont la position a disparu (ADR 0048, amendement 1).

À chaque passage (``run``), dans le fil du connecteur : lire en base ce qui attend et ce qui est levé, lire les
positions au plus une fois toutes les ``MIN_GAP_SECONDS``, écrire la levée prouvée, puis seulement libérer les entrées.

- **La commande reste ``UNKNOWN``** au journal et au registre des issues inconnues. Seules les entrées sont libérées :
  ``stop_move_unknown`` retient tout autre déplacement de stop sur cette position. Il le lit en base, donc même après un
  redémarrage, et même si le service a oublié de rouvrir la commande au registre ; avant la première lecture de la base,
  il retient tous les déplacements de stop.
- **Une levée non écrite ne libère rien.** Après une réponse perdue, le passage suivant relit la base : la levée y est,
  ou deux nouvelles lectures la refont.
- **Au démarrage**, les entrées sont retenues jusqu'à une première lecture de la base. Une levée trouvée en base, que ce
  processus n'a pas écrite avec succès, les retient jusqu'à deux lectures valables sans aucune des positions levées.
- **Une position levée qui reparaît** retient toutes les entrées, avec un journal critique, jusqu'à deux nouvelles
  lectures valables. ``seen`` le constate aussi sur toute autre lecture des positions.
- **Une sortie ne passe jamais ici** et n'attend rien d'ici.

Entre deux lectures d'une même preuve, chaque passage vérifie la liaison au serveur. Une coupure plus brève qu'un
passage peut échapper (hypothèse ``H-XM-RELINK-POSITIONS``, à vérifier en démo).

**Au service qui le composera** : rouvrir d'abord au registre chaque commande ``UNKNOWN`` (``OutstandingBook.reopen``) ;
donner ``released_commands`` à la passerelle, et ``stop_move_unknown`` au répartiteur, **pas** celui du registre ;
appeler ``run`` à chaque passage, ``seen`` et ``doubt`` sur les autres lectures. Aucun service ne le compose encore :
le service simulé ne déplace aucun stop.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from datetime import datetime
from typing import Final, Protocol
from uuid import UUID

from traderia.observability.logging import get_logger

from .attested_positions import MIN_GAP_SECONDS, AbsencePairs, AttestedPositions
from .reconcile import OutstandingBook
from .settlement import stop_move_released

_log = get_logger(__name__)
_HOLD: Final = "retenue du compte"


class WaitingMove(Protocol):
    """Déplacement de stop ``UNKNOWN``, sans levée."""

    @property
    def command_id(self) -> UUID: ...
    @property
    def position_ticket(self) -> int: ...
    @property
    def unknown_since(self) -> datetime: ...


class ReleasedMove(Protocol):
    @property
    def command_id(self) -> UUID: ...
    @property
    def position_ticket(self) -> int: ...
    @property
    def reading_ids(self) -> tuple[UUID, UUID]: ...


class Moves(Protocol):
    @property
    def pending(self) -> Sequence[WaitingMove]: ...
    @property
    def released(self) -> Sequence[ReleasedMove]: ...


class ReleaseStore(Protocol):
    """La base du compte. Toute erreur de ``release`` laisse la commande bloquante."""

    def moves(self) -> Moves: ...

    def release(
        self, command_id: UUID, position_ticket: int, *, first: AttestedPositions, second: AttestedPositions
    ) -> None: ...


class PositionsReading(Protocol):
    def linked(self) -> bool: ...

    def read(self) -> AttestedPositions: ...


class StopMoveReleases:
    def __init__(
        self,
        *,
        account_ref: str,
        store: ReleaseStore,
        reader: PositionsReading,
        outstanding: OutstandingBook,
        monotonic: Callable[[], float],
    ) -> None:
        self._ref = account_ref
        self._store = store
        self._reader = reader
        self._outstanding = outstanding
        self._monotonic = monotonic
        self._pairs = AbsencePairs()
        self._released: dict[UUID, int] = {}
        self._waiting: frozenset[int] | None = None  # positions en attente d'une levée ; ``None`` : base jamais lue
        self._told: set[UUID] = set()
        self._tried_at: float | None = None
        outstanding.hold()  # la base n'est pas encore lue : une levée existe peut-être

    @property
    def released_commands(self) -> frozenset[UUID]:
        """Commandes levées, telles que la base les a rendues ou reçues."""
        return frozenset(self._released)

    def stop_move_unknown(self, position_ticket: int) -> bool:
        """Un autre déplacement de stop doit-il attendre ? Dans le doute, oui : le stop du courtier reste en place."""
        return (
            self._waiting is None
            or position_ticket in self._waiting
            or position_ticket in self._released.values()
            or self._outstanding.stop_move_unknown(position_ticket)
        )

    def run(self) -> bool:
        """``False`` : la base, une lecture ou une écriture a manqué ; le passage suivant reprend."""
        try:
            moves = self._store.moves()
        except Exception as error:  # signalé, jamais silencieux : rien n'est libéré
            _log.warning("stop_move_release.base_unread", account_ref=self._ref, error_type=type(error).__name__)
            return False
        self._waiting = frozenset(move.position_ticket for move in moves.pending)
        self._tell_missing(moves.pending)
        for move in moves.released:
            if move.command_id not in self._released:  # d'un autre processus, ou écrite malgré une réponse perdue
                self._hold()
            self._free(move.command_id, move.position_ticket, move.reading_ids)
        if not self._released:
            self._outstanding.free()
        if not moves.pending and not self._released:
            self._pairs.doubt()
            return True
        if not self._due():
            return self._still_linked()
        return self._read(moves.pending)

    def seen(self, tickets: Collection[int]) -> None:
        """Toute lecture complète des positions du compte, faite par qui que ce soit. Une position encore attendue
        recommence son attente ; une position levée retient les entrées."""
        found = frozenset(tickets)
        self._pairs.seen(found)
        back = sorted(found & frozenset(self._released.values()))
        if not back:
            return
        self._hold()
        _log.critical("stop_move_release.position_back", account_ref=self._ref, position_tickets=back)

    def doubt(self) -> None:
        """Liaison vue coupée, ou session perdue, par qui que ce soit : toute attente recommence."""
        self._pairs.doubt()

    def _hold(self) -> None:
        self._pairs.forget(_HOLD)
        self._outstanding.hold()

    def _tell_missing(self, pending: Sequence[WaitingMove]) -> None:
        """Commandes que la base dit sans issue et que le registre ignore : un défaut du service, dit une fois."""
        known = {entry.command_id for entry in self._outstanding.entries()} | self._told
        for move in pending:
            if move.command_id not in known:
                self._told.add(move.command_id)
                _log.critical("stop_move_release.not_in_book", account_ref=self._ref, command_id=str(move.command_id))

    # --- lectures

    def _due(self) -> bool:
        if self._tried_at is None:
            return True
        elapsed = self._monotonic() - self._tried_at
        return not 0 <= elapsed < MIN_GAP_SECONDS

    def _still_linked(self) -> bool:
        if not self._pairs.waiting or self._reader.linked():
            return True
        _log.warning("stop_move_release.link_lost", account_ref=self._ref)
        self._pairs.doubt()
        return False

    def _read(self, pending: Sequence[WaitingMove]) -> bool:
        try:
            reading = self._reader.read()
        except Exception as error:  # signalé, jamais silencieux : le moindre doute recommence l'attente
            self._tried_at = self._monotonic()
            self._pairs.doubt()
            _log.warning("stop_move_release.reading_unproven", account_ref=self._ref, error_type=type(error).__name__)
            return False
        self._tried_at = reading.ended
        self.seen(reading.tickets)
        self._confirm(reading)
        return all([self._settle(move, reading) for move in pending])  # toutes, même après un échec

    def _confirm(self, reading: AttestedPositions) -> None:
        """Fin d'une retenue : deux lectures sans aucune des positions levées."""
        if not self._outstanding.held:
            return
        if self._pairs.observe(_HOLD, frozenset(self._released.values()), reading) is not None:
            self._pairs.forget(_HOLD)
            self._outstanding.free()
            _log.info("stop_move_release.hold_ended", account_ref=self._ref)

    def _settle(self, move: WaitingMove, reading: AttestedPositions) -> bool:
        proof = self._pairs.observe(
            move.command_id, frozenset({move.position_ticket}), reading, after=move.unknown_since
        )
        if proof is None:
            return True
        try:
            self._store.release(move.command_id, move.position_ticket, first=proof.first, second=proof.second)
        except Exception as error:  # refusée ou sans réponse : rien n'est libéré, la base dira au passage suivant
            refusal = getattr(error, "refusal", None)
            _log.critical(
                "stop_move_release.not_written" if refusal is None else "stop_move_release.refused",
                account_ref=self._ref,
                command_id=str(move.command_id),
                error_type=type(error).__name__,
                refusal=None if refusal is None else str(refusal),
            )
            return False
        self._pairs.forget(move.command_id)
        self._free(move.command_id, move.position_ticket, (proof.first.reading_id, proof.second.reading_id))
        return True

    def _free(self, command_id: UUID, position_ticket: int, reading_ids: tuple[UUID, UUID]) -> None:
        self._released[command_id] = position_ticket
        entry = next((e for e in self._outstanding.entries() if e.command_id == command_id), None)
        if entry is not None and not entry.released:
            self._outstanding.apply(command_id, stop_move_released(reading_ids))


__all__ = ["Moves", "PositionsReading", "ReleaseStore", "ReleasedMove", "StopMoveReleases", "WaitingMove"]
