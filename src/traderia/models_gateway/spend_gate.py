"""Contrôle avant chaque appel payant (ADR 0041 révisée, n°7, N7-1 et N7-2). Aucun résultat n'est réutilisé : le
contrôle complet est refait à chaque appel, ce qui respecte le délai de 15 minutes au plus de l'ADR sans cache.

Dans l'ordre, chaque point refusant seul :
1. horloge : jamais avant le dernier instant vu ici, inscrit en base ou publié chez le témoin ;
2. installation : base, hôte et base vivante concordent, et c'est celle attendue ;
3. registre et témoin : égaux, témoin de cette installation, publié il y a 26 h au plus ;
4. fichier d'autorisation : présent, signé par une clé ``aispend-*``, identique à la dernière autorisation inscrite
   pour cette installation ;
5. révocations : ni le document ni la clé ne sont révoqués, en base comme chez le témoin ;
6. contenu : montant positif, période en cours dans un seul mois, durée configurée, passerelle, rôle de base et
   politique ;
7. enveloppe de l'appel non nulle.

``authorize`` rend alors les montants signés (quotidien et enveloppe de l'appel), que le grand livre applique dans la
même opération atomique que la réservation (décision V17-k) : le plafond effectif est le plus petit de la base et de la
signature. La passerelle rappelle ``authorize`` juste avant l'envoi effectif : un document retiré, révoqué ou échu entre
la réservation et l'envoi arrête l'appel, et des montants qui ne couvrent plus ceux de la réservation aussi ; rien ne
part. ``admit`` en est la forme booléenne, sans appelant en production.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta
from pathlib import Path

from traderia.core.ports import Clock

from .budget import BudgetScope, SpendBound
from .envelopes import EnvelopeError, check_scope, signed_bound
from .spend_authorization import (
    SPEND_KEY_PREFIX,
    AuthorizationVerifier,
    SpendAuthorizationPayload,
    SpendExpectations,
    SpendRefusedError,
    month_end,
)
from .spend_register import (
    InstallationIdentity,
    RegisterEntry,
    SpendRegister,
    SpendWitness,
    compare,
    revoked,
    sha256,
)


class SignedSpendGate:
    def __init__(
        self,
        *,
        authorization_path: Path,
        policy_path: Path,
        verifier: AuthorizationVerifier,
        register: SpendRegister,
        witness: SpendWitness,
        identity: InstallationIdentity,
        clock: Clock,
        expected: SpendExpectations,
    ) -> None:
        self._authorization = authorization_path
        self._policy = policy_path
        self._verifier = verifier
        self._register = register
        self._witness = witness
        self._identity = identity
        self._clock = clock
        self._expected = expected
        self._latest: datetime | None = None

    def authorize(self, scope: BudgetScope) -> SpendBound | str:
        try:
            return self._check(scope)
        except SpendRefusedError as exc:
            return str(exc)

    def admit(self, scope: BudgetScope) -> str | None:
        granted = self.authorize(scope)
        return granted if isinstance(granted, str) else None

    def _check(self, scope: BudgetScope) -> SpendBound:
        now = self._clock.now()
        if self._latest is not None and now < self._latest:
            raise SpendRefusedError("horloge reculée : IA payante refusée")
        self._latest = now
        known = self._durable_state(now)
        raw = _read(self._authorization, "fichier d'autorisation")
        verified = self._verifier.verify(raw)
        if not verified.key_id.startswith(SPEND_KEY_PREFIX):
            raise SpendRefusedError("seule une clé de dépense peut autoriser")
        # Seule la dernière autorisation inscrite compte. Celles d'une installation précédente (avant une restauration)
        # restent en historique ; une dernière autorisation pour une autre installation est refusée plus bas, par sa
        # cible signée.
        current = [e for e in known if e.kind == "AUTHORIZATION"]
        if not current or current[-1].raw_sha256 != sha256(raw):
            raise SpendRefusedError("fichier différent de la dernière autorisation inscrite")
        if revoked(known, document_id=verified.payload.document_id, key_id=verified.key_id):
            raise SpendRefusedError("autorisation ou clé révoquée")
        self._check_document(verified.payload, now)
        try:
            envelope = check_scope(scope)
        except EnvelopeError as exc:
            raise SpendRefusedError(str(exc)) from None
        if verified.payload.envelopes.amount(envelope) <= 0:
            raise SpendRefusedError(f"enveloppe {envelope} nulle")
        return signed_bound(verified.payload.envelopes, daily_usd=verified.payload.daily_usd, envelope=envelope)

    def _durable_state(self, now: datetime) -> tuple[RegisterEntry, ...]:
        """Installation, registre et témoin concordants ; horloge jamais avant eux. Rend les enregistrements."""
        if self._identity.deployment_id() != self._expected.deployment_id:
            raise SpendRefusedError("installation différente de celle attendue")
        entries = self._register.entries()
        witness = self._witness.read()
        if now < max([e.recorded_at for e in entries] + [witness.published_at]):
            raise SpendRefusedError("horloge antérieure au registre ou au témoin : IA payante refusée")
        compare(entries, witness, deployment_id=self._expected.deployment_id, now=now)
        return entries  # égaux au témoin : une révocation connue d'un seul des deux a déjà coupé

    def _check_document(self, document: SpendAuthorizationPayload, now: datetime) -> None:
        expected = self._expected
        if document.daily_usd <= 0:
            raise SpendRefusedError("autorisation nulle : IA payante coupée")
        # Défense en profondeur, hors de portée d'un test : le contenu signé exige déjà ``issued_at <= valid_from`` et
        # ``valid_until <= month_end(valid_from)``. Ces deux contrôles ne tiendraient seuls que si cette règle cédait.
        if document.issued_at > now:
            raise SpendRefusedError("autorisation signée dans le futur")
        if not document.valid_from <= now < min(document.valid_until, month_end(document.valid_from)):
            raise SpendRefusedError("hors de la période autorisée")
        if document.valid_until - document.issued_at > timedelta(days=expected.max_validity_calendar_days):
            raise SpendRefusedError("période plus longue que la durée configurée")
        targets = (document.deployment_id, document.gateway_ref, document.base_role)
        if targets != (expected.deployment_id, expected.gateway_ref, expected.base_role):
            raise SpendRefusedError("autorisation d'une autre installation, passerelle ou rôle de base")
        if hashlib.sha256(_read(self._policy, "politique de budgets")).hexdigest() != document.policy_sha256:
            raise SpendRefusedError("politique de budgets différente de celle signée")


def _read(path: Path, what: str) -> bytes:
    try:
        return path.read_bytes()
    except OSError:
        raise SpendRefusedError(f"{what} absent ou illisible : IA payante refusée") from None
