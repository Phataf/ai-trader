"""Vérification des documents signés par le propriétaire ou par l'évaluateur de la porte (jalon 1.1, étape 4).

Ordre des contrôles : enveloppe lisible, signature Ed25519 et forme canonique (``open_envelope``), puis règles de
temps et de mode à l'instant ``now`` de l'horloge injectée. Un document réel, quel qu'il soit, passe d'abord par
``ensure_real_trading_unlocked`` : tant que le réel est verrouillé (ADR 0006 et 0026), il est refusé.

Un mandat de démo dépend aussi du type de la base où il s'enregistre. Sur une base ``SIMULATION``, il cite un seul
compte de session ``sim-sNN``, porte son nom et fixe un budget total de perte. Partout ailleurs, et si l'appelant ne dit
rien, il ne vise que des comptes ``xm-demo-*``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import ValidationError

from traderia.config.loading import ConfigError
from traderia.config.simulation_session import SIMULATION_SESSION_PATTERN
from traderia.core.contracts import (
    CalendarVerification,
    ContractModel,
    Mandate,
    QualificationCertificate,
    RealUnlockDocument,
    RearmDocument,
    RecettePhasePlan,
    SignedEnvelope,
    TradingMode,
    unsupported_exit_refusals,
)
from traderia.core.contracts.documents import MAX_CALENDAR_VERIFICATION_AGE
from traderia.core.provenance import EnvironmentKind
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


def _demo_accounts(mandate: Mandate, environment: EnvironmentKind) -> None:
    refs = mandate.account_refs
    if environment is not EnvironmentKind.SIMULATION:
        if any(not ref.startswith(DEMO_ACCOUNT_PREFIX) for ref in refs):
            raise DocumentRefusedError("un mandat de démo ne vise que des comptes de démo (xm-demo-*)")
        return
    if any(re.fullmatch(SIMULATION_SESSION_PATTERN, ref) is None for ref in refs):
        raise DocumentRefusedError("base de simulation : un mandat ne vise qu'un compte de session (sim-s01 à sim-s99)")
    if len(refs) != 1:
        raise DocumentRefusedError("base de simulation : un mandat vise un seul compte de session")
    if mandate.mandate_id != refs[0]:
        raise DocumentRefusedError("base de simulation : un mandat porte le nom de sa session")
    if mandate.loss_budget.total_usd is None:
        raise DocumentRefusedError("base de simulation : un mandat fixe un budget total de perte")


def _check_mandate(mandate: Mandate, now: datetime, environment: EnvironmentKind) -> None:
    if mandate.mode is TradingMode.REAL:
        ensure_real_trading_unlocked()
    else:
        _demo_accounts(mandate, environment)
    if now >= mandate.valid_until:
        raise DocumentRefusedError("mandat expiré")  # valid_from futur : mandat en attente, admis


def _check_phase_plan(plan: RecettePhasePlan, now: datetime, environment: EnvironmentKind) -> None:
    if environment is not EnvironmentKind.SIMULATION:
        if not plan.account_ref.startswith(DEMO_ACCOUNT_PREFIX):
            raise DocumentRefusedError("un plan de phase ne vise qu'un compte de démo (xm-demo-*)")
    elif re.fullmatch(SIMULATION_SESSION_PATTERN, plan.account_ref) is None:
        raise DocumentRefusedError("base de simulation : un plan ne vise qu'un compte de session (sim-sNN)")
    if now >= plan.valid_until:
        raise DocumentRefusedError("plan de phase expiré")  # valid_from futur : plan en attente, admis
    if refusals := unsupported_exit_refusals(plan):
        raise DocumentRefusedError(" ; ".join(refusals))


def check_applicable(
    document: ContractModel, now: datetime, *, environment: EnvironmentKind = EnvironmentKind.OPERATIONAL
) -> None:
    """Règles de temps et de mode d'un document dont la signature est déjà vérifiée. ``environment`` : type lu dans la
    base ; un appelant qui n'en lit aucune obtient la règle ``OPERATIONAL``."""
    match document:
        case RealUnlockDocument():
            ensure_real_trading_unlocked()
            _window(now, document.valid_from, document.valid_until, "déverrouillage du réel")
        case Mandate():
            _check_mandate(document, now, environment)
        case RecettePhasePlan():
            _check_phase_plan(document, now, environment)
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
    envelope: SignedEnvelope,
    model_type: type[M],
    public_keys: Mapping[str, Ed25519PublicKey],
    *,
    now: datetime,
    environment: EnvironmentKind = EnvironmentKind.OPERATIONAL,
) -> Verified[M]:
    verified = open_envelope(envelope, model_type, public_keys)
    check_applicable(verified.document, now, environment=environment)
    return verified
