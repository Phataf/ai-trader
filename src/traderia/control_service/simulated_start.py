"""Démarrage d'une session **simulée**, et constat d'une fin restée sans trace.

Ordre du démarrage : verrou de la base, lecture des faits, constat des sessions sans fin, contrôles, bail du compte,
tirage de la clé, événement « session commencée ». Le verrou vient avant toute lecture : de deux démarrages simultanés,
un seul lit la base. Il se garde jusqu'à la fin de la session.

- **Session précédente sans fin** : sous le verrou, puis sous le bail de son compte, ce qui coupe l'ancien processus, la
  fin est écrite « non constatée » à l'heure du constat. Le démarrage se refuse ensuite toujours.
- **Refus ou panne** : ce qui a été pris est rendu, le bail d'abord. Un rendu impossible est journalisé et ne cache pas
  la première erreur ; le serveur reprend le verrou avec la connexion.
- ``constate_sessions`` écrit les fins manquantes sans rien démarrer. C'est la première étape de l'ordre du propriétaire
  : constater, signer, enregistrer, démarrer."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import Protocol

from traderia.control.keys import HmacKeyRing
from traderia.control_service.simulated_session import (
    BaseFacts,
    EmergencyStop,
    EndKind,
    Session,
    SessionEnd,
    SignedMandate,
    start_refusals,
    to_constate,
)
from traderia.core.ports import Clock
from traderia.observability.logging import get_logger

_log = get_logger(__name__)


class SessionBusyError(RuntimeError):
    """Une session tient le verrou de la base : rien n'a été lu ni écrit."""


class StartRefusedError(RuntimeError):
    """Démarrage refusé, avec toutes ses raisons."""

    def __init__(self, refusals: tuple[str, ...]) -> None:
        self.refusals = refusals
        super().__init__("session simulée refusée : " + " ; ".join(refusals))


class SessionNotNamedError(RuntimeError):
    """L'action vise une autre session que celle de la base : rien n'est écrit."""


@dataclass(frozen=True, slots=True, kw_only=True)
class StartFacts:
    """Une seule lecture, sous le verrou. ``names_of_number`` : comptes de la base qui portent déjà le numéro fictif de
    la session demandée."""

    sessions: tuple[Session, ...]
    recorded: Mapping[str, BaseFacts]
    stops: tuple[EmergencyStop, ...] | None
    mandate: SignedMandate | None
    accounts_with_commands: frozenset[str]
    names_of_number: frozenset[str]
    stop_asked: bool  # le fichier de demande d'arrêt de cette session existe déjà


class StartPort(Protocol):
    """Rempli par la racine de composition. Toute panne lève."""

    def take_lock(self) -> None:
        """``SessionBusyError`` aussitôt si une session le tient ; jamais d'attente."""
        ...

    def release_lock(self) -> None: ...

    def facts(self, account_ref: str | None) -> StartFacts:
        """``None`` : constat seul, aucune session demandée."""
        ...

    def take_lease(self, account_ref: str) -> None: ...

    def release_lease(self, account_ref: str) -> None: ...

    def record_started(self, account_ref: str, *, key_id: str) -> None: ...

    def record_end(self, account_ref: str, finished: SessionEnd) -> None: ...


def start_session(
    port: StartPort, account_ref: str, *, clock: Clock, keyring: Callable[[], HmacKeyRing]
) -> HmacKeyRing:
    """Rend le trousseau de la session commencée ; le verrou et le bail restent pris."""
    port.take_lock()
    leased = False
    try:
        found = port.facts(account_ref)
        _constate(port, found, clock)
        refusals = start_refusals(
            account_ref,
            now=clock.now(),
            sessions=found.sessions,
            recorded=found.recorded,
            stops=found.stops,
            mandate=found.mandate,
            accounts_with_commands=found.accounts_with_commands,
        )
        if found.names_of_number - {account_ref}:
            refusals += ("numéro fictif déjà porté par un autre compte",)
        if found.stop_asked and all(item.account_ref != account_ref for item in found.sessions):
            refusals += (
                f"demande d'arrêt déjà présente ou illisible (fichier {account_ref}.stop) : la session s'arrêterait "
                "à son premier passage. Rien n'est consommé. Vérifiez d'où vient ce fichier, déplacez-le hors du "
                "dossier de la simulation, puis relancez",
            )
        if refusals:
            raise StartRefusedError(refusals)
        port.take_lease(account_ref)
        leased = True
        ring = keyring()
        port.record_started(account_ref, key_id=ring.active_key_id)
    except BaseException:
        if leased:
            _give_back("lease", lambda: port.release_lease(account_ref))
        _give_back("lock", port.release_lock)
        raise
    return ring


def constate_sessions(port: StartPort, *, clock: Clock, named: str | None = None) -> tuple[str, ...]:
    """Écrit « fin non constatée » pour chaque session restée sans fin, et rend leurs comptes. Ne démarre rien.
    ``named`` : session que la personne croit sans fin ; ``SessionNotNamedError`` si ce n'est pas le cas."""
    port.take_lock()
    try:
        found = port.facts(None)
        missing = to_constate(found.sessions, found.recorded)
        if named is not None and named not in missing:
            raise SessionNotNamedError(f"{named} : aucune fin à constater ({_named(missing)})")
        return _constate(port, found, clock)
    finally:
        _give_back("lock", port.release_lock)


def check_stop(account_ref: str, *, busy: bool, sessions: tuple[Session, ...]) -> None:
    """Une demande d'arrêt ne vise que la session en cours. ``busy`` : un processus tient le verrou de la base."""
    if not busy:
        raise SessionNotNamedError(f"{account_ref} : aucune session en cours sur cette base")
    running = tuple(item.account_ref for item in sessions if item.end is None)
    if account_ref not in running:
        raise SessionNotNamedError(f"{account_ref} : ce n'est pas la session en cours ({_named(running)})")


def _named(names: tuple[str, ...]) -> str:
    return ", ".join(names) or "aucune"


def _constate(port: StartPort, found: StartFacts, clock: Clock) -> tuple[str, ...]:
    names = to_constate(found.sessions, found.recorded)
    for name in names:
        base = found.recorded.get(name)
        port.take_lease(name)
        try:
            port.record_end(
                name,
                SessionEnd(
                    kind=EndKind.NOT_CONSTATED,
                    at=clock.now(),
                    limits=(),
                    limits_touched=None,  # le passage coupé a pu en toucher une sans rien écrire
                    ledger_seq=None if base is None else base.ledger_seq,
                    open_positions=None if base is None else base.open_positions,
                    resting_orders=None,
                    unsettled_commands=None if base is None else base.unsettled_commands,
                ),
            )
        finally:
            _give_back("lease", partial(port.release_lease, name))
        _log.critical("simulated_session.end_not_constated", account_ref=name)
    return names


def _give_back(what: str, release: Callable[[], None]) -> None:
    try:
        release()
    except Exception as error:  # la première erreur prime ; celle-ci est dite, jamais silencieuse
        _log.error("simulated_session.release_failed", what=what, error_type=type(error).__name__)


__all__ = [
    "SessionBusyError",
    "SessionNotNamedError",
    "StartFacts",
    "StartPort",
    "StartRefusedError",
    "check_stop",
    "constate_sessions",
    "start_session",
]
