"""Ce que la passerelle d'un compte laisse partir, selon ce qu'elle sait de son journal durable (jalon 1.7.3).

``AccountGateway`` se place entre le répartiteur (``dispatch.Dispatcher``) et le journal des commandes : le répartiteur
la reçoit comme journal, et ``entry_doubts`` comme contrôle d'entrée.

- **Fermée** : au démarrage, et après une écriture du journal en échec ou incertaine, sauf l'issue d'une entrée
  réconciliée (plus bas). Rien ne part et rien ne s'écrit, sorties comprises : aucun envoi sans journal. Seule une
  reconstruction complète (``rebuild``) la rouvre. Tant qu'elle échoue, le stop serveur et le gardien sont les seules
  protections du compte.
- **Sorties seules** (``exits_open``) : une commande du compte est sans issue certaine, ou sa suite est abîmée. Une
  fermeture, une réduction, une annulation ou un stop resserré part ; une entrée est annulée, car gardée elle partirait
  plus tard à un ancien prix. Un déplacement de stop ``UNKNOWN`` levé en base ne compte plus (ADR 0048, amendement 1).
- **Ouverte aux entrées** (``entries_open``) : la passerelle n'a plus de doute **pour ce qui la concerne**. Une entrée
  ne part que si le carnet des sorties se dit ouvert lui aussi, et si le contrôle d'entrée n'a aucun doute.

Avant un envoi, un refus certain du journal (rien n'est écrit, rien n'est parti) ne retient que les entrées, jusqu'à la
relecture du journal (``open_entries``) : une entrée refusée ne doit pas retenir une fermeture. Après un envoi, tout
échec d'écriture ferme la passerelle, même un refus certain : la base garde ``SENDING``. Deux exceptions, pour l'issue
d'une entrée écrite **avec son numéro** (``move_entry``), sinon un numéro refusé retiendrait les sorties :

- **juste après l'envoi**, la passerelle écrit aussitôt l'issue seule, ``UNKNOWN``. Si la base l'accepte, elle répond et
  elle sait que l'issue manque : seules les entrées attendent. Si elle refuse aussi, tout se ferme ;
- **après une réconciliation**, la base garde ``UNKNOWN`` ou l'issue réglée : il n'y a rien d'autre à écrire.

Dans les deux cas, ni ``UNKNOWN`` ni une issue réglée ne fait renvoyer l'ordre.

Pendant une reconstruction, une commande qui refuse de façon certaine de passer ``UNKNOWN`` est **mise de côté** : elle
reste ``SENDING``, ne repart jamais et retient les entrées, sans retenir aucune sortie. La reconstruction suivante la
réessaie. Si la dernière lecture la montre dans un autre état, une écriture tardive avait abouti : il n'y a rien à
signaler.

**Un seul fil** expédie, reconstruit et réconcilie pour un compte : une reconstruction pendant un envoi déclarerait son
issue inconnue avant qu'il parte. La passerelle retient le fil de sa première reconstruction et refuse les autres
(``GatewayThreadError``).

**Ce que la composition du service doit faire** : rappeler ``rebuild`` avec un délai et une alerte, y compris quand son
balayage périodique des échéances échoue, car ce balayage écrit au journal sans passer par ici.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Collection, Mapping
from datetime import datetime
from functools import partial
from typing import Final, Protocol
from uuid import UUID

import structlog

from traderia.core.contracts import ExecutionReport
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import Clock

from .dispatch import CommandJournal
from .entry_start import StartJournal
from .outcome_reports import EntryJournal

_log = structlog.get_logger(__name__)

_NO_OUTCOME: Final = "envoi sans issue écrite, constaté à la reconstruction"
_NO_NUMBER: Final = "issue et numéro d'ordre refusés ensemble après l'envoi"


class GatewayClosedError(RuntimeError):
    """La passerelle est fermée : rien n'est lu, écrit ni envoyé. La commande reste telle quelle au journal."""


class GatewayThreadError(RuntimeError):
    """Appel d'un autre fil que celui de la première reconstruction : défaut de composition, rien n'est écrit."""


class AccountJournal(CommandJournal, Protocol):
    """Journal durable, avec ce qu'une reconstruction lit et écrit."""

    def unsettled(self, account_ref: str) -> Mapping[UUID, CommandStatus | None]:
        """Commandes du compte sans issue certaine (``SENDING``, ``UNKNOWN``) ; ``None`` : suite abîmée."""
        ...

    def expire_overdue(self, account_ref: str, now: datetime) -> tuple[UUID, ...]:
        """Écrit ``EXPIRED`` sur chaque commande échue et jamais remise."""
        ...


class AccountGateway:
    """``reread`` relit les positions du compte ; il lève s'il ne le peut pas. Il n'exige pas la liste des ordres en
    attente : elle ne retient aucune sortie (ADR 0058, § 5, point 9), et chaque entrée la relit. ``book_open`` dit si le
    carnet des sorties est ouvert pour ce compte ; une lecture qui lève vaut « non ». ``entry_gate`` rend les doutes du
    contrôle d'entrée (``entry_gate.EntryGate``). ``nothing_written`` dit si une erreur du journal prouve que rien n'est
    écrit ; dans le doute, non. ``released`` : déplacements de stop levés (``stop_move_releases``) ; illisible, aucun
    ne l'est, et les sorties n'en dépendent pas. ``entries`` : le même journal, quand il garde aussi le numéro d'ordre
    d'une entrée (``outcome_reports``). ``starts`` : le même encore, quand il écrit ce que le compte portait juste
    avant l'envoi (``entry_start``)."""

    def __init__(
        self,
        journal: AccountJournal,
        *,
        account_ref: str,
        reread: Callable[[], None],
        book_open: Callable[[str], bool],
        entry_gate: Callable[[str], tuple[str, ...]],
        nothing_written: Callable[[Exception], bool],
        clock: Clock,
        released: Callable[[], Collection[UUID]] = frozenset,
        entries: EntryJournal | None = None,
        starts: StartJournal | None = None,
    ) -> None:
        self._journal = journal
        self._account_ref = account_ref
        self._reread = reread
        self._book_open = book_open
        self._entry_gate = entry_gate
        self._nothing_written = nothing_written
        self._clock = clock
        self._released = released
        self._entries = entries
        self._starts = starts
        self._exits_open = False
        self._entries_open = False
        self._thread: int | None = None  # fil de la première reconstruction

    @property
    def exits_open(self) -> bool:
        """Le journal est sûr : une sortie peut partir."""
        return self._exits_open

    @property
    def entries_open(self) -> bool:
        """La passerelle seule ne retient plus les entrées. Ne dit rien du carnet des sorties ni du gardien, que
        ``entry_doubts`` lit pour chaque entrée."""
        return self._entries_open

    # --- port ``CommandJournal`` du répartiteur ---

    def status(self, command_id: UUID) -> CommandStatus | None:
        self._check_open()
        return self._journal.status(command_id)

    def move(self, command_id: UUID, before: CommandStatus, after: CommandStatus, reason: str) -> None:
        self._write(command_id, before, after, partial(self._journal.move, command_id, before, after, reason))

    # --- port ``StartJournal`` des entrées ---

    def start_entry(self, command_id: UUID, reason: str, numbers_before: frozenset[int]) -> None:
        write = partial(self._start_entry, command_id, reason, numbers_before)
        self._write(command_id, CommandStatus.PENDING, CommandStatus.SENDING, write)

    def _start_entry(self, command_id: UUID, reason: str, numbers_before: frozenset[int]) -> None:
        if self._starts is None:  # défaut de composition : rien n'est écrit, la passerelle se ferme
            raise ValueError("aucun journal ne garde ce que le compte portait avant l'envoi")
        self._starts.start_entry(command_id, reason, numbers_before)

    # --- port ``EntryJournal`` des comptes rendus ---

    def move_entry(
        self, command_id: UUID, before: CommandStatus, after: CommandStatus, reason: str, report: ExecutionReport
    ) -> bool:
        return self._write(
            command_id,
            before,
            after,
            partial(self._move_entry, command_id, before, after, reason, report),
            joint=True,
        )

    def _move_entry(
        self, command_id: UUID, before: CommandStatus, after: CommandStatus, reason: str, report: ExecutionReport
    ) -> bool:
        if self._entries is None:  # défaut de composition : rien n'est écrit, la passerelle se ferme
            raise ValueError("aucun journal ne garde le numéro d'ordre d'une entrée")
        return self._entries.move_entry(command_id, before, after, reason, report)

    def _write[T](
        self,
        command_id: UUID,
        before: CommandStatus,
        after: CommandStatus,
        write: Callable[[], T],
        *,
        joint: bool = False,
    ) -> T:
        self._check_thread()
        self._check_open()
        try:
            written = write()
        except BaseException as error:  # un arrêt brutal laisse lui aussi l'écriture incertaine
            if before is CommandStatus.PENDING and isinstance(error, Exception) and self._certain(error):
                self._hold_entries(command_id, "refus du journal avant l'envoi")
            elif joint and before is CommandStatus.UNKNOWN and isinstance(error, Exception):
                self._hold_entries(command_id, "issue réconciliée non écrite")
            else:
                self._close()  # d'abord : un arrêt brutal pendant la seconde écriture trouve tout fermé
                try:
                    alone = joint and before is CommandStatus.SENDING and isinstance(error, Exception)
                    if alone and self._outcome_alone(command_id):
                        self._exits_open = True
                        self._hold_entries(command_id, "issue et numéro non écrits ensemble")
                finally:
                    if not self._exits_open:
                        _log.critical(
                            "gateway.closed",
                            account_ref=self._account_ref,
                            command_id=str(command_id),
                            before=before.value,
                            after=after.value,
                            error=type(error).__name__,
                        )
            raise
        if after is CommandStatus.UNKNOWN:
            self._hold_entries(command_id, "issue inconnue")
        return written

    def _outcome_alone(self, command_id: UUID) -> bool:
        """Écrit ``UNKNOWN`` sans numéro, juste après un envoi. ``False`` : la base ne répond pas, ou elle refuse, par
        exemple parce que l'écriture commune avait tenu."""
        if self._entries is None:  # défaut de composition
            return False
        try:
            self._journal.move(command_id, CommandStatus.SENDING, CommandStatus.UNKNOWN, _NO_NUMBER)
        except Exception as error:
            _log.warning("gateway.unknown_not_written", account_ref=self._account_ref, error=type(error).__name__)
            return False
        return True

    # --- ouverture ---

    def rebuild(self) -> bool:
        """Refait tout depuis le journal et le courtier, dans cet ordre : une commande restée ``SENDING`` devient
        ``UNKNOWN``, les commandes échues expirent, puis les positions sont relues, après la dernière écriture. Un échec
        laisse la passerelle fermée et rend ``False`` ; l'essai suivant reprend du début. Seule exception : une commande
        mise de côté."""
        if self._thread is None:
            self._thread = threading.get_ident()
        self._check_thread()
        self._close()
        refused: dict[UUID, str] = {}
        try:
            for command_id, state in self._journal.unsettled(self._account_ref).items():
                if state is CommandStatus.SENDING:
                    refused.update(self._declare_unknown(command_id))
            self._journal.expire_overdue(self._account_ref, self._clock.now())
            self._reread()
            unsettled = self._journal.unsettled(self._account_ref)
        except Exception as error:  # jamais silencieux ; le texte de l'erreur peut nommer un serveur
            _log.critical("gateway.rebuild_failed", account_ref=self._account_ref, error=type(error).__name__)
            return False
        self._exits_open, self._entries_open = True, not self._waited(unsettled)
        self._tell_set_aside(refused, unsettled)
        _log.info("gateway.rebuilt", account_ref=self._account_ref, entries_open=self._entries_open)
        return True

    def _declare_unknown(self, command_id: UUID) -> Mapping[UUID, str]:
        """Rend la commande et l'erreur si le journal refuse de façon certaine ; rien si l'écriture a tenu."""
        try:
            self._journal.move(command_id, CommandStatus.SENDING, CommandStatus.UNKNOWN, _NO_OUTCOME)
        except Exception as error:
            if not self._certain(error):  # bail perdu, base injoignable : tout le compte est concerné
                raise
            return {command_id: type(error).__name__}
        return {}

    def _tell_set_aside(self, refused: Mapping[UUID, str], unsettled: Mapping[UUID, CommandStatus | None]) -> None:
        for command_id, error in refused.items():
            if unsettled.get(command_id) is CommandStatus.SENDING:
                _log.critical(
                    "gateway.command_set_aside",
                    account_ref=self._account_ref,
                    command_id=str(command_id),
                    error=error,
                )

    def open_entries(self) -> bool:
        """Relit le journal et ouvre aux entrées si toutes les commandes du compte ont une issue certaine. Sans effet
        sur une passerelle fermée : seule une reconstruction la rouvre."""
        self._check_thread()
        if not self._exits_open:
            return False
        try:
            self._entries_open = not self._waited(self._journal.unsettled(self._account_ref))
        except Exception as error:
            self._entries_open = False
            _log.warning("gateway.entries_unreadable", account_ref=self._account_ref, error=type(error).__name__)
        return self._entries_open

    def _waited(self, unsettled: Mapping[UUID, CommandStatus | None]) -> frozenset[UUID]:
        """Commandes que les entrées attendent encore. Seule une commande ``UNKNOWN`` peut être levée."""
        unknown = frozenset(key for key, state in unsettled.items() if state is CommandStatus.UNKNOWN)
        if not unknown:
            return frozenset(unsettled)
        try:
            released = frozenset(self._released())
        except Exception as error:
            _log.warning("gateway.releases_unreadable", account_ref=self._account_ref, error=type(error).__name__)
            released = frozenset()
        return frozenset(unsettled) - (unknown & released)

    # --- contrôle d'entrée du répartiteur ---

    def entry_doubts(self, account_ref: str) -> tuple[str, ...]:
        """Raisons de refuser une entrée ; vide si la passerelle, le carnet et le contrôle d'entrée sont d'accord. Une
        sortie ne passe jamais par ici."""
        if account_ref != self._account_ref:
            return ("compte que cette passerelle ne tient pas",)
        if not self._entries_open:
            return ("passerelle non ouverte aux entrées",)
        if not self._book():
            return ("carnet des sorties non ouvert",)
        return self._entry_gate(account_ref)

    def _book(self) -> bool:
        try:
            return self._book_open(self._account_ref)
        except Exception as error:
            _log.warning("gateway.book_unreadable", account_ref=self._account_ref, error=type(error).__name__)
            return False

    # --- fermeture ---

    def _check_thread(self) -> None:
        if self._thread is not None and self._thread != threading.get_ident():
            raise GatewayThreadError("passerelle appelée d'un autre fil que le sien")

    def _check_open(self) -> None:
        if not self._exits_open:
            raise GatewayClosedError("passerelle fermée : journal à reconstruire")

    def _close(self) -> None:
        self._exits_open = self._entries_open = False

    def _hold_entries(self, command_id: UUID, reason: str) -> None:
        self._entries_open = False
        _log.warning("gateway.entries_held", account_ref=self._account_ref, command_id=str(command_id), reason=reason)

    def _certain(self, error: Exception) -> bool:
        try:
            return self._nothing_written(error)
        except Exception as unable:  # dans le doute, l'écriture est incertaine
            _log.warning("gateway.error_unjudged", account_ref=self._account_ref, error=type(unable).__name__)
            return False


__all__ = ["AccountGateway", "AccountJournal", "GatewayClosedError", "GatewayThreadError"]
