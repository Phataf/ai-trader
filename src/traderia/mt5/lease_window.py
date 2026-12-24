"""Fenêtre d'envoi sous bail prouvé (risque A : processus suspendu entre sa dernière réservation et ``order_send``).

Un successeur ne peut reprendre le bail d'un terminal qu'après ``LEASE_STALE_SECONDS`` = 30 s sans battement (horloge de
la base, migration 0007). Un envoi n'est donc admis que si la dernière preuve locale du bail a moins de
``LEASE_SEND_WINDOW_SECONDS`` = 20 s : 10 s de marge pour l'écart entre les horloges et le délai de la base. La preuve
est l'instant monotone pris **avant** le dernier appel réussi de prise, de battement, ou de départ d'une sortie, qui bat
le bail dans la même instruction (``storage.db.command_journal``) ; il précède le ``heartbeat_at`` écrit par la base.

**Une seule horloge, la preuve d'abord.** La preuve de ``ConnectorLease`` et le contrôle de l'adaptateur lisent la même
horloge monotone (``time.monotonic`` en production, injectée aux deux). ``lease_fresh_at`` lit la preuve, puis l'heure :
alors ``proven_at <= now``, et un battement réussi entre les deux lectures ne fait pas refuser un envoi à tort. Sur deux
horloges différentes, cette garantie tombe : une preuve plus récente que l'heure est alors refusée.

**Course conservatrice, nommée.** Un battement réussi après la lecture de la preuve ne compte pas pour cet envoi : c'est
l'ancienne preuve qui est jugée. Au pire, l'envoi est refusé à 20 s ; il n'est jamais admis à tort.

**Résidu nommé.** Il reste les quelques instructions entre ce contrôle et l'entrée dans ``order_send``. Une suspension
qui tombe exactement là n'est pas bornée ici. Le côté successeur la couvre, tant que l'envoi arrive dans le délai de
H-MT5-SEND-TIMEOUT : une commande d'une génération antérieure n'est jamais tenue pour absente avant ce délai (après la
fusion des chantiers en cours).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final, Protocol

LEASE_SEND_WINDOW_SECONDS: Final = 20.0


class LeaseProof(Protocol):
    def proven_at(self) -> float | None:
        """Instant monotone pris avant la dernière prise, le dernier battement ou le dernier renouvellement réussis ;
        ``None`` sans preuve."""
        ...


def lease_fresh(lease: LeaseProof | None, now: float) -> bool:
    """Vrai seulement si la preuve a moins de 20 s, sur la même horloge monotone. Sans bail ni preuve : faux."""
    if lease is None:
        return False
    proven = lease.proven_at()
    if proven is None or now < proven:
        return False
    return now - proven < LEASE_SEND_WINDOW_SECONDS


def lease_fresh_at(lease: LeaseProof | None, monotonic: Callable[[], float]) -> bool:
    """Contrôle avant l'envoi : lit la preuve **d'abord**, puis l'heure, sur la même horloge monotone."""
    proven = None if lease is None else lease.proven_at()
    now = monotonic()
    if proven is None or now < proven:
        return False
    return now - proven < LEASE_SEND_WINDOW_SECONDS
