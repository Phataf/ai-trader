"""Vérification des documents signés par le propriétaire ou par l'évaluateur de la porte (jalon 1.1, étape 4).

Ordre des contrôles : enveloppe lisible, signature Ed25519 et forme canonique (``open_envelope``), puis règles de
temps et de mode à l'instant ``now`` de l'horloge injectée. Un document réel, quel qu'il soit, passe d'abord par
``ensure_real_trading_unlocked`` : tant que le réel est verrouillé (ADR 0006 et 0026), il est refusé.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import ValidationError

from traderia.config.loading import ConfigError
from traderia.core.contracts import (
    CalendarVerification,
    ContractModel,
    Mandate,
    QualificationCertificate,
    RealUnlockDocument,
    RearmDocument,
    SignedEnvelope,
    TradingMode,
)
from traderia.core.contracts.documents import MAX_CALENDAR_VERIFICATION_AGE
from traderia.core.safety import ensure_real_trading_unlocked
from traderia.core.signing import Verified, open_envelope

DEMO_ACCOUNT_PREFIX = "xm-demo-"


class DocumentRefusedError(Exception):
    """Document correctement signé mais inapplicable maintenant (expiré, pas encore valide, mode incohérent)."""


def load_envelope(path: Path) -> SignedEnvelope:
    try:
        return SignedEnvelope.model_validate_json(path.read_bytes())
    except OSError as exc:
        raise ConfigError(f"{path} : illisible ({exc.strerror})") from exc
    except ValidationError as exc:
        raise ConfigError(f"{path} : enveloppe signée absente ou non conforme") from exc


def _window(now: datetime, start: datetime, end: datetime, what: str) -> None:
    if now < start:
        raise DocumentRefusedError(f"{what} pas encore valide")
    if now >= end:
        raise DocumentRefusedError(f"{what} expiré")


def check_applicable(document: ContractModel, now: datetime) -> None:
    """Règles de temps et de mode d'un document dont la signature est déjà vérifiée."""
    match document:
        case RealUnlockDocument():
            ensure_real_trading_unlocked()
            _window(now, document.valid_from, document.valid_until, "déverrouillage du réel")
        case Mandate():
            if document.mode is TradingMode.REAL:
                ensure_real_trading_unlocked()
            elif any(not ref.startswith(DEMO_ACCOUNT_PREFIX) for ref in document.account_refs):
                raise DocumentRefusedError("un mandat de démo ne vise que des comptes de démo (xm-demo-*)")
            if now >= document.valid_until:
                raise DocumentRefusedError("mandat expiré")  # valid_from futur : mandat en attente, admis
        case RearmDocument():
            _window(now, document.issued_at, document.valid_until, "document de réarmement")
        case QualificationCertificate():
            if now >= document.expires_at:
                raise DocumentRefusedError("certificat de qualification expiré")
        case CalendarVerification():
            if document.verified_at > now:
                raise DocumentRefusedError("vérification du calendrier datée de l'avenir")
            if now - document.verified_at > MAX_CALENDAR_VERIFICATION_AGE:
                raise DocumentRefusedError("vérification du calendrier de plus de 24 heures (ADR 0046)")
        case _:
            pass


def verify_document[M: ContractModel](
    envelope: SignedEnvelope, model_type: type[M], public_keys: Mapping[str, Ed25519PublicKey], *, now: datetime
) -> Verified[M]:
    verified = open_envelope(envelope, model_type, public_keys)
    check_applicable(verified.document, now)
    return verified
