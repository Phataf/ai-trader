"""Séparation des provenances (règle absolue 8), dans le noyau pour servir au connecteur comme à la collecte (qui
n'importe pas ``traderia.mt5``). Proposée par l'ADR 0034 ; adaptée au type d'environnement à son acceptation.

Le connecteur et la collecte ne choisissent jamais la provenance d'une donnée : ils la lisent sur le port
(``MarketDataPort.data_origin``), qui la déclare sans paramètre de configuration possible :

- ``FakeBroker`` déclare ``SIMULATED`` (propriété en lecture seule, sans option de construction) ;
- l'adaptateur MetaTrader5 (jalon 1.4) déclare ``XM_DEMO`` seulement après la vérification du compte connecté.

``operational_origin`` est le seul passage vers une provenance XM sur les contrats opérationnels (``SymbolSpec``,
``AccountSnapshot``, ``DealRecord``, ``TradeRecord``…) : il refuse une source simulée ou externe, et une source XM d'un
autre mode que celui configuré. Depuis les contrats v2 (ADR 0034), une donnée simulée porte ``SIMULATED`` jusque dans
ces contrats, en démo seulement ; la base ``OPERATIONAL`` la refusera (migration ``0003``), et les tests ne
construisent ``XM_DEMO`` que dans une liste fermée de fichiers (``tests/unit/test_xm_label_guard.py``). Les magasins
rangent le simulé à part (``origin=SIMULATED``) et les lectures exigent des provenances nommées.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from typing import Any, Final, Literal, Protocol

from .contracts.enums import XM_ORIGINS, DataOrigin, TradingMode
from .ports import Clock
from .signing import canonical_json, sha256_hex


class OriginSource(Protocol):
    """Toute source qui déclare sa provenance : ``MarketDataPort``, ``BrokerPort``."""

    @property
    def data_origin(self) -> DataOrigin: ...


class ProvenanceError(RuntimeError):
    """Une donnée d'une source non XM, ou d'un autre mode, allait devenir une donnée opérationnelle XM."""


def expected_xm_origin(mode: TradingMode) -> DataOrigin:
    return DataOrigin.XM_REAL if mode is TradingMode.REAL else DataOrigin.XM_DEMO


def operational_origin(port: OriginSource, mode: TradingMode) -> DataOrigin:
    """Provenance XM à porter sur les contrats construits depuis ``port`` pour un compte du mode ``mode``.

    Lève ``ProvenanceError`` si le port n'est pas une source XM (``SIMULATED``, ``EXTERNAL_HISTORICAL``) ou si sa
    provenance ne correspond pas au mode configuré."""
    declared = port.data_origin
    if declared not in XM_ORIGINS:
        raise ProvenanceError(f"source {declared.value} : aucune donnée opérationnelle XM ne peut en être tirée")
    if declared is not expected_xm_origin(mode):
        raise ProvenanceError("provenance de la source incohérente avec le mode configuré")
    return declared


class EnvironmentKind(StrEnum):
    """Type d'environnement d'une base (ADR 0034 §3), inscrit par la migration ``0003`` et jamais modifiable."""

    OPERATIONAL = "OPERATIONAL"  # base des services : données XM seulement dans la chaîne d'exécution
    SIMULATION = "SIMULATION"  # tests, rejeux, essais de l'agent et du contrôle : données SIMULATED seulement


def environment_refusal(port_origin: DataOrigin, kind: EnvironmentKind) -> str | None:
    """Raison de refuser de démarrer un service dont le port déclare ``port_origin`` sur une base de type ``kind``
    (``None`` : compatible). Port XM sur base ``OPERATIONAL`` ; port ``SIMULATED`` sur base ``SIMULATION`` ; tout
    autre couple est refusé, y compris un historique externe, qui n'alimente jamais la chaîne d'exécution."""
    if kind is EnvironmentKind.OPERATIONAL and port_origin in XM_ORIGINS:
        return None
    if kind is EnvironmentKind.SIMULATION and port_origin is DataOrigin.SIMULATED:
        return None
    return f"source {port_origin.value} incompatible avec une base {kind.value}"


# ------------------------------------------------------------------------------------------------------------------
# Reçu de provenance XM (ADR 0034, proposé par le chantier 1 au jalon 1.4, partie B ; revue de la coordination)
#
# OBLIGATION DATÉE : à partir du jalon 1.5, le chemin d'écriture de la collecte appelle ``verify`` avant d'écrire une
# ligne XM (``XM_DEMO``, ``XM_REAL``), et un test prouve qu'une ligne XM sans reçu est refusée. Tant qu'aucun écrivain
# n'appelle ``verify`` (jalon 1.4), cette exigence n'est PAS encore en vigueur. Une ligne ``SIMULATED`` n'en demande
# aucun. La clé ne vit que dans le processus du connecteur : la collecte qui écrit tourne dans CE processus, sinon le
# reçu ne prouverait rien. Le reçu lie la lecture à SA session vérifiée (numéro, compte, terminal, paquet), à
# l'opération lue, à ses heures (horloge injectée) et aux DONNÉES EFFECTIVEMENT OBTENUES (empreinte canonique des
# lignes écrites). Il est scellé par une clé tirée au hasard à l'ouverture de chaque session vérifiée et gardée en
# mémoire du seul processus du connecteur : un reçu fabriqué, recopié d'une autre session ou d'autres données, ou une
# simple étiquette ``XM_DEMO`` ne passent pas ``ReceiptAuthority.verify``. Une session fermée invalide ses reçus.
#
# ``verify`` ne CONSOMME pas le reçu : rejouer un reçu valide réécrit les mêmes lignes. L'écriture reste donc
# idempotente (clés naturelles ou contraintes d'unicité) ; un test d'intégration du jalon 1.5 le prouve.
#
# Défense en profondeur, PAS une barrière de sécurité : tout code du même processus peut lire la clé ou appeler
# ``issue``. Les barrières restent le port (provenance déclarée par l'adaptateur vérifié), ``operational_origin``, les
# déclencheurs de la migration 0003 et le refus de démarrer selon ``EnvironmentKind``. Aucun numéro de session n'est
# persisté (ce serait changer des contrats figés : ADR nécessaire).
# ------------------------------------------------------------------------------------------------------------------


class ReceiptError(ProvenanceError):
    """Reçu absent, invalide, d'une session fermée, ou qui ne correspond pas aux lignes à écrire."""


@dataclass(frozen=True, slots=True)
class VerifiedSession:
    """Session constatée vérifiée par le connecteur (compte conforme, paquet officiel)."""

    data_origin: DataOrigin
    account_ref: str
    session_epoch: int
    terminal_build: int
    module_version: str


@dataclass(frozen=True, slots=True)
class ProvenanceReceipt:
    data_origin: DataOrigin  # XM seulement
    account_ref: str
    session_epoch: int
    verified_at: datetime  # UTC, horloge injectée, à l'ouverture de la session dans l'autorité
    terminal_build: int
    module_version: str
    operation: str  # lecture concernée (ex. ``copy_ticks_range``)
    read_started_at: datetime
    read_finished_at: datetime
    payload_sha256: str  # empreinte canonique des lignes issues de la lecture
    mac: str  # HMAC-SHA256 des champs ci-dessus, clé de la session


class ReceiptedRow(Protocol):
    @property
    def account_ref(self) -> str: ...

    @property
    def data_origin(self) -> DataOrigin: ...


class AuditRecorder(Protocol):
    """``traderia.storage.audit.AuditLog`` ou équivalent (le noyau n'importe pas le stockage)."""

    def record(
        self,
        category: Literal["DATA"],
        action: str,
        *,
        subject_id: str | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> object: ...


def payload_digest(rows: Sequence[object]) -> str:
    """Empreinte canonique des données obtenues (contrats, valeurs du port) ; aucun nombre flottant admis."""
    return sha256_hex(canonical_json(list(rows)))


def _mac_input(fields: Mapping[str, object]) -> bytes:
    return RECEIPT_DOMAIN + canonical_json(dict(fields))


RECEIPT_DOMAIN: Final = b"traderia.provenance-receipt.v1\x00"


class ReceiptAuthority:
    """Une par processus de connecteur : ouvre et ferme les sessions vérifiées, émet et vérifie les reçus."""

    def __init__(self, clock: Clock, audit: AuditRecorder, *, key_factory: Callable[[int], bytes] = os.urandom) -> None:
        self._clock = clock
        self._audit = audit
        self._key_factory = key_factory
        self._session: VerifiedSession | None = None
        self._verified_at: datetime | None = None
        self._key: bytes | None = None
        self._last_epoch = 0

    @property
    def current_epoch(self) -> int | None:
        return self._session.session_epoch if self._session is not None else None

    def open_session(self, session: VerifiedSession) -> None:
        if session.data_origin not in XM_ORIGINS:
            raise ReceiptError("reçu de provenance : sessions XM seulement (une source simulée n'en a pas besoin)")
        if session.session_epoch <= self._last_epoch:
            raise ReceiptError("numéro de session déjà vu : une session ne se rouvre jamais")
        self._session, self._last_epoch = session, session.session_epoch
        self._verified_at = self._clock.now()
        self._key = self._key_factory(32)
        self._audit.record(
            "DATA",
            "mt5.session.verified",
            subject_id=session.account_ref,
            payload={
                "account_ref": session.account_ref,
                "session_epoch": session.session_epoch,
                "data_origin": session.data_origin.value,
                "terminal_build": session.terminal_build,
                "module_version": session.module_version,
            },
        )

    def close_session(self) -> None:
        """Session perdue ou fermée : ses reçus ne valent plus rien (clé oubliée)."""
        self._session, self._verified_at, self._key = None, None, None

    def _fields(self, receipt: ProvenanceReceipt) -> dict[str, object]:
        return {
            "data_origin": receipt.data_origin,
            "account_ref": receipt.account_ref,
            "session_epoch": receipt.session_epoch,
            "verified_at": receipt.verified_at,
            "terminal_build": receipt.terminal_build,
            "module_version": receipt.module_version,
            "operation": receipt.operation,
            "read_started_at": receipt.read_started_at,
            "read_finished_at": receipt.read_finished_at,
            "payload_sha256": receipt.payload_sha256,
        }

    def issue(
        self, *, session_epoch: int, operation: str, read_started_at: datetime, rows: Sequence[ReceiptedRow]
    ) -> ProvenanceReceipt:
        """Reçu des lignes ``rows`` tirées d'une lecture commencée à ``read_started_at`` sous ``session_epoch``."""
        session, key, verified_at = self._session, self._key, self._verified_at
        if session is None or key is None or verified_at is None or session.session_epoch != session_epoch:
            raise ReceiptError("aucune session vérifiée ouverte sous ce numéro : pas de reçu")
        if read_started_at.tzinfo is None or read_started_at.utcoffset() is None:
            raise ReceiptError("heure de lecture sans fuseau : refusée")
        _check_rows(rows, session.data_origin, session.account_ref)
        draft = ProvenanceReceipt(
            data_origin=session.data_origin,
            account_ref=session.account_ref,
            session_epoch=session_epoch,
            verified_at=verified_at,
            terminal_build=session.terminal_build,
            module_version=session.module_version,
            operation=operation,
            read_started_at=read_started_at,
            read_finished_at=self._clock.now(),
            payload_sha256=payload_digest(rows),
            mac="",
        )
        mac = hmac.new(key, _mac_input(self._fields(draft)), hashlib.sha256).hexdigest()
        return replace(draft, mac=mac)

    def verify(self, receipt: ProvenanceReceipt, rows: Sequence[ReceiptedRow]) -> None:
        """À appeler par l'écriture : lève ``ReceiptError`` si le reçu ne prouve pas ces lignes-là, maintenant."""
        session, key = self._session, self._key
        if session is None or key is None or receipt.session_epoch != session.session_epoch:
            raise ReceiptError("reçu d'une session fermée ou inconnue")
        expected = hmac.new(key, _mac_input(self._fields(receipt)), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, receipt.mac):
            raise ReceiptError("reçu non scellé par la session : fabriqué ou altéré")
        if receipt.read_started_at > receipt.read_finished_at or receipt.verified_at > receipt.read_started_at:
            raise ReceiptError("heures du reçu incohérentes")
        _check_rows(rows, receipt.data_origin, receipt.account_ref)
        if payload_digest(rows) != receipt.payload_sha256:
            raise ReceiptError("les lignes à écrire ne sont pas celles de la lecture attestée")


def _check_rows(rows: Sequence[ReceiptedRow], origin: DataOrigin, account_ref: str) -> None:
    if not rows:
        raise ReceiptError("reçu d'une lecture vide : rien à attester")
    for row in rows:
        if row.data_origin is not origin or row.account_ref != account_ref:
            raise ReceiptError("ligne d'une autre provenance ou d'un autre compte que la session attestée")
