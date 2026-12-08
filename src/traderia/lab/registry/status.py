"""Décisions du propriétaire sur les statuts : écriture vérifiée et lecture vérifiée (ADR 0036, point 6).

La base contrôle la **structure** d'une ligne ``OWNER`` (enveloppe présente, champs concordants, tête du journal,
fenêtre d'enregistrement) ; elle ne vérifie pas la signature Ed25519. Ce module le fait, des deux côtés :

- ``PgLabRegistry.record_owner_status`` : ``open_envelope`` (clés ``owner-*`` seulement) **avant** toute écriture,
  puis ``status_change_refusals`` contre la spécification enregistrée, la tête du journal et l'horloge du service ;
- ``verify_status_journal`` : relit tout le journal d'une version et revérifie chaque ligne ``OWNER`` (empreinte du
  texte stocké, signature, concordance). Une ligne qui échoue est tenue pour **inexistante** : le statut retombe sur
  le dernier changement vérifié, et l'anomalie est rendue (et journalisée), jamais tue. Les lignes qui suivent une
  ligne non vérifiée dépendent d'elle (journal lié à sa tête) : elles ne comptent pas non plus.

Seule cette lecture vérifiée donne un statut à un consommateur. La fenêtre d'une décision ne borne que son
enregistrement (ADR 0036, point 7) : une fenêtre échue ne retire rien à une ligne déjà enregistrée. Un statut
enregistré ne vaut jamais qualification.

``verify_status_journal`` et ses types vivent désormais dans le noyau (``traderia.core.status_journal``, jalon 1.6 :
le Risk Engine la lit sans importer le laboratoire) ; ce module les réexporte, inchangés.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from traderia.core.contracts import SignedEnvelope, StrategyStatusDecision
from traderia.core.signing import SignatureError, open_envelope
from traderia.core.status_journal import (
    OWNER_KEY_PREFIX,
    JournalRow,
    StatusAnomaly,
    VerifiedStatus,
    owner_keys,
    verify_status_journal,
)
from traderia.lab.registry.errors import LabRegistryError


class OwnerDecisionRefusedError(LabRegistryError):
    """Décision du propriétaire refusée avant toute écriture (signature, clé, concordance, journal, fenêtre)."""

    def __init__(self, reasons: Sequence[str]) -> None:
        self.reasons = tuple(reasons)
        super().__init__("décision du propriétaire refusée : " + " ; ".join(self.reasons))


def open_owner_decision(
    envelope: SignedEnvelope, public_keys: Mapping[str, Ed25519PublicKey]
) -> tuple[StrategyStatusDecision, str]:
    """Vérifie la signature (clé ``owner-*``) puis le document ; rend la décision et l'empreinte de ce qui est
    signé. ``OwnerDecisionRefusedError`` sinon."""
    try:
        verified = open_envelope(envelope, StrategyStatusDecision, owner_keys(public_keys))
    except SignatureError as error:
        raise OwnerDecisionRefusedError([str(error)]) from error
    return verified.document, verified.envelope_sha256


__all__ = [
    "OWNER_KEY_PREFIX",
    "JournalRow",
    "OwnerDecisionRefusedError",
    "StatusAnomaly",
    "VerifiedStatus",
    "open_owner_decision",
    "owner_keys",
    "verify_status_journal",
]
