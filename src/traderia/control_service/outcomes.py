"""Résultat d'un jugement, ou d'une mise à jour du registre.

``Judged`` porte les deux décisions, acceptées ou refusées par une règle. ``NotJudged`` dit que le service n'a pas pu
juger : ce n'est **pas** un refus de risque. Les deux types ne partagent aucun champ de décision, se comptent à part et
portent des événements de journal différents. Un code est toujours fermé, jamais un texte.

Une mise à jour du registre ne juge rien : ``Refreshed`` ou ``NotRefreshed``, mêmes codes, comptée à part.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType
from uuid import UUID

from traderia.core.contracts import ComplianceDecision, RiskDecision
from traderia.observability.logging import get_logger

_log = get_logger(__name__)


class NotJudgedCode(StrEnum):
    ACCOUNT_UNEXPECTED = "ACCOUNT_UNEXPECTED"
    READ_FAILED = "READ_FAILED"  # une lecture indispensable manque ou a échoué ; cause : ``ReadPiece``
    READING_OUTDATED = "READING_OUTDATED"  # plus ancienne que le dernier état du registre
    MANDATE_MISSING = "MANDATE_MISSING"  # sans mandat, pas de registre
    MANDATE_UNSUPPORTED = "MANDATE_UNSUPPORTED"  # clause signée que rien ne sait encore appliquer
    CYCLE_NOT_STARTED = "CYCLE_NOT_STARTED"
    CYCLE_ENDED = "CYCLE_ENDED"  # sa clôture attend l'ADR 0042
    DEALS_REFUSED = "DEALS_REFUSED"  # cause : ``DealCode``
    EXPOSURE_UNKNOWN = "EXPOSURE_UNKNOWN"  # cause : ``ExposureCode`` ou ``ReadPiece``
    LEDGER_REFUSED = "LEDGER_REFUSED"
    LEDGER_STATE_LOST = "LEDGER_STATE_LOST"  # registre entamé, dernier état connu absent
    REGISTER_NOT_OPENED = "REGISTER_NOT_OPENED"  # l'ouvrir n'est pas l'affaire du service
    REGISTER_CONFLICT = "REGISTER_CONFLICT"  # une autre écriture a avancé la tête
    REGISTER_WRITE_FAILED = "REGISTER_WRITE_FAILED"  # écrit ou non : le prochain jugement le saura
    LOSS_LOCK_UNWRITTEN = (
        "LOSS_LOCK_UNWRITTEN"  # budget de perte atteint, pas encore inscrit ; cause : ce qui l'empêche
    )
    RISK_INPUT_UNKNOWN = "RISK_INPUT_UNKNOWN"  # cause : ``RiskInputCode``
    ORDER_TYPE_NOT_SIMULATED = "ORDER_TYPE_NOT_SIMULATED"  # service simulé : ouvertures au marché seulement
    ORDER_TYPE_NOT_HANDLED = "ORDER_TYPE_NOT_HANDLED"  # service XM : idem, aucune autre entrée ne sait se relire
    PRICE_NOT_BOUNDED = "PRICE_NOT_BOUNDED"  # mode d'exécution qui ignore l'écart demandé : rien ne borne le prix
    INTENT_EXPIRED = "INTENT_EXPIRED"  # échue dans la file, avant d'être jugée : rien ne s'est lu pour elle
    DECISIONS_MISMATCH = (
        "DECISIONS_MISMATCH"  # décisions d'une autre intention, ou compte qui n'est pas celui du service
    )
    EARLIER_INTENT_UNPROVEN = "EARLIER_INTENT_UNPROVEN"  # une intention d'avant le démarrage n'a pas encore son issue
    SERVICE_ERROR = "SERVICE_ERROR"  # exception imprévue, journalisée


class ReadPiece(StrEnum):
    """Le fait qui manque."""

    BROKER = "BROKER"
    RESTING_ORDERS = "RESTING_ORDERS"
    ACCOUNT = "ACCOUNT"
    DEALS = "DEALS"
    UNSETTLED_ENTRIES = "UNSETTLED_ENTRIES"
    EXITS_DUE = "EXITS_DUE"
    CONTROL = "CONTROL"
    COMMAND_OWNERS = "COMMAND_OWNERS"
    REGISTER = "REGISTER"
    STRATEGY_STATUS = "STRATEGY_STATUS"
    HORIZON = "HORIZON"
    POSITION_PRICE = "POSITION_PRICE"
    RESTING_MARGIN = "RESTING_MARGIN"
    EARLIER_OUTCOMES = "EARLIER_OUTCOMES"


class JudgementStoppedError(Exception):
    """Arrête un jugement : devient un ``NotJudged``, jamais une décision."""

    def __init__(self, code: NotJudgedCode, cause: StrEnum | None = None) -> None:
        super().__init__(code.value)
        self.code, self.cause = code, cause


def _closed(code: object, cause: object) -> None:
    if not isinstance(code, NotJudgedCode) or not isinstance(cause, StrEnum | None):
        raise TypeError("code et cause : codes fermés, jamais un texte")


@dataclass(frozen=True, slots=True)
class Judged:
    account_ref: str
    risk: RiskDecision
    compliance: ComplianceDecision

    def __post_init__(self) -> None:
        if self.risk.intent_id != self.compliance.intent_id:
            raise ValueError("les deux décisions portent sur la même intention")


@dataclass(frozen=True, slots=True)
class NotJudged:
    account_ref: str
    intent_id: UUID
    code: NotJudgedCode
    cause: StrEnum | None = None  # code fermé du module qui a refusé, quand il en a un

    def __post_init__(self) -> None:
        _closed(self.code, self.cause)


Judgement = Judged | NotJudged


class JudgementLog:
    """Compte et journalise chaque jugement. Les compteurs vivent en mémoire et repartent de zéro au démarrage."""

    def __init__(self) -> None:
        self._judged = 0
        self._not_judged: dict[tuple[NotJudgedCode, StrEnum | None], int] = {}

    @property
    def judged(self) -> int:
        return self._judged

    @property
    def not_judged(self) -> Mapping[tuple[NotJudgedCode, StrEnum | None], int]:
        return MappingProxyType(self._not_judged)

    def record(self, judgement: Judgement) -> None:
        if isinstance(judgement, Judged):
            self._judged += 1
            _log.info(
                "entry_judged",
                intent_id=str(judgement.risk.intent_id),
                account_ref=judgement.account_ref,
                risk_status=judgement.risk.status.value,
                compliance_status=judgement.compliance.status.value,
            )
            return
        key = (judgement.code, judgement.cause)
        self._not_judged[key] = self._not_judged.get(key, 0) + 1
        _log.warning(
            "entry_not_judged",
            intent_id=str(judgement.intent_id),
            account_ref=judgement.account_ref,
            code=judgement.code.value,
            cause=None if judgement.cause is None else judgement.cause.value,
        )


@dataclass(frozen=True, slots=True)
class Refreshed:
    account_ref: str
    mandate_id: str
    as_of: datetime
    written: bool
    locked: bool  # budget de perte atteint : les entrées sont refusées
    mandate_expired: bool = False  # registre tenu sur le dernier mandat signé, expiré ; les entrées restent refusées


@dataclass(frozen=True, slots=True)
class NotRefreshed:
    account_ref: str
    code: NotJudgedCode
    cause: StrEnum | None = None

    def __post_init__(self) -> None:
        _closed(self.code, self.cause)


RefreshResult = Refreshed | NotRefreshed


class RefreshLog:
    """Mises à jour du registre, comptées à part des jugements. En mémoire seulement."""

    def __init__(self) -> None:
        self._refreshed = 0
        self._not_refreshed: dict[tuple[NotJudgedCode, StrEnum | None], int] = {}

    @property
    def refreshed(self) -> int:
        return self._refreshed

    @property
    def not_refreshed(self) -> Mapping[tuple[NotJudgedCode, StrEnum | None], int]:
        return MappingProxyType(self._not_refreshed)

    def record(self, result: RefreshResult) -> None:
        if isinstance(result, Refreshed):
            self._refreshed += 1
            return
        key = (result.code, result.cause)
        self._not_refreshed[key] = self._not_refreshed.get(key, 0) + 1
        _log.warning(
            "register_not_refreshed",
            account_ref=result.account_ref,
            code=result.code.value,
            cause=None if result.cause is None else result.cause.value,
        )
