"""Protocole de fichiers entre le connecteur Python et le gardien MQL5 (dossier Common\\Files du terminal).

Fichiers, un jeu par compte (<login> = numéro de compte) :
- traderia_<login>_heartbeat.json : écrit par le connecteur toutes les 5 secondes ;
- traderia_<login>_lock.json : écrit par le connecteur ou par le gardien quand un arrêt d'urgence est actif ;
- traderia_<login>_guardian.json : écrit par le gardien toutes les secondes (état, actions, événements) ;
- traderia_<login>_config.json : écrit par le connecteur, paramètres du gardien tirés du mandat signé (ADR 0027) ;
- traderia_calendar_<YYYYMMDD>.json : export du calendrier économique par le gardien.
Écriture atomique : fichier temporaire puis renommage. Encodage UTF-8, JSON compact.

Protocole 2 (ADR 0051) : l'état, le battement et la configuration portent ``protocol`` 2 ; le verrou garde ``protocol``
1, sa forme n'ayant pas changé. Un document de protocole 1 n'est jamais lu comme un document de protocole 2.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, ClassVar, Literal

from pydantic import Field, StrictBool, model_validator

from .base import ContractModel, Login, Sha256Hex, ShortText, Slug, UtcDatetime
from .enums import KillSwitchLevel

PROTOCOL_VERSION = 2


class GuardianRules(ContractModel):
    """Règles du gardien, fixées par le mandat signé (ADR 0027). Le gardien peut fermer ou réduire, jamais ouvrir ni
    élargir un stop ; il agit même si Python ou PostgreSQL est indisponible."""

    CONTRACT_VERSION: ClassVar[int] = 2  # ADR 0051 : ``qualified_ea_version``

    heartbeat_stale_seconds: Annotated[int, Field(ge=15, le=600)] = 60
    on_heartbeat_stale: Literal["ALERT_ONLY", "CLOSE_ALL"] = "ALERT_ONLY"
    close_unprotected_after_seconds: Annotated[int, Field(ge=1, le=60)] = 5  # position sans stop
    margin_level_emergency_pct: Annotated[Decimal, Field(gt=0, le=1000)] | None = None  # fermeture sous ce niveau
    # Version du gardien qualifiée, signée avec le mandat : le contrôle d'entrée la compare à ``ea_version``. Nulle,
    # aucune entrée n'est permise.
    qualified_ea_version: Annotated[str, Field(min_length=1, max_length=16)] | None = None


class GuardianConfig(ContractModel):
    """Paramètres remis au gardien par le connecteur. ``mandate_envelope_sha256`` rattache la configuration au mandat
    signé ; le gardien renvoie l'empreinte de la configuration qu'il applique (``GuardianStatus.config_sha256``) et le
    connecteur bloque toute nouvelle prise de risque en cas d'écart."""

    CONTRACT_VERSION: ClassVar[int] = 2  # ADR 0051

    protocol: Literal[2] = 2
    login: Login
    mandate_id: Slug
    mandate_version: Annotated[int, Field(ge=1)]
    mandate_envelope_sha256: Sha256Hex
    written_at_utc: UtcDatetime
    rules: GuardianRules
    managed_magics: Annotated[tuple[Annotated[int, Field(ge=0)], ...], Field(min_length=1)]


class LockSeen(ContractModel):
    """Le verrou que le connecteur a lu en place dans le fichier et que son journal connaît (ADR 0051).

    Les deux textes sont ceux du fichier du verrou, tels qu'écrits : le gardien les compare comme du texte, jamais
    comme des dates reconverties. L'origine n'est pas ramenée à une origine connue du service."""

    origin: Annotated[str, Field(min_length=1, max_length=40)]
    since_utc: Annotated[str, Field(min_length=1, max_length=40)]


class Heartbeat(ContractModel):
    CONTRACT_VERSION: ClassVar[int] = 2  # ADR 0051

    protocol: Literal[2] = 2
    login: Annotated[int, Field(gt=0)]
    seq: Annotated[int, Field(ge=0)]
    written_at_utc: UtcDatetime
    connector_state: Literal["STARTING", "CONNECTED", "DEGRADED", "PAUSED", "STOPPING"]
    kill_level: KillSwitchLevel
    lock_seen: LockSeen | None  # obligatoire : nul dit « aucun verrou reconnu », jamais « non renseigné »


class LockFile(ContractModel):
    protocol: Literal[1] = 1
    login: Annotated[int, Field(gt=0)]
    level: KillSwitchLevel
    since_utc: UtcDatetime
    origin: Annotated[str, Field(max_length=40)]
    reason: ShortText


class GuardianEvent(ContractModel):
    at_server: Annotated[str, Field(max_length=32)]
    code: Annotated[str, Field(pattern=r"^[A-Z_]{3,40}$")]
    detail: ShortText = ""


class GuardianTradeFlags(ContractModel):
    """Les cinq indicateurs dont ``GuardianStatus.can_close`` est le ET, pour le diagnostic. Aucune donnée de compte."""

    terminal_connected: StrictBool
    terminal_trade_allowed: StrictBool
    mql_trade_allowed: StrictBool
    account_trade_allowed: StrictBool
    account_trade_expert: StrictBool

    def all_set(self) -> bool:
        return all(self.model_dump().values())

    def missing(self) -> tuple[str, ...]:
        """Noms des indicateurs à faux, pour le diagnostic."""
        return tuple(name for name, value in self.model_dump().items() if not value)


class GuardianStatus(ContractModel):
    CONTRACT_VERSION: ClassVar[int] = 2  # ADR 0051

    protocol: Literal[2] = 2
    login: Annotated[int, Field(gt=0)]
    written_at_server: Annotated[str, Field(max_length=32)]
    ea_version: Annotated[str, Field(max_length=16)]
    balance: Decimal
    equity: Decimal
    margin_level_pct: Decimal | None = None
    lock_state: KillSwitchLevel
    heartbeat_age_seconds: Annotated[int, Field(ge=0)]
    positions_open: Annotated[int, Field(ge=0)]
    positions_without_stop: Annotated[int, Field(ge=0)]
    config_sha256: Sha256Hex | None = None  # empreinte de la GuardianConfig appliquée ; None = aucune configuration
    can_close: StrictBool  # recalculé à chaque cycle : le ET des cinq indicateurs de ``trade_flags``
    trade_flags: GuardianTradeFlags
    guardian_magic: Annotated[int, Field(ge=1)]  # le numéro magique avec lequel le gardien ferme
    events: tuple[GuardianEvent, ...] = ()

    @model_validator(mode="after")
    def _can_close_is_the_and_of_the_flags(self) -> GuardianStatus:
        if self.can_close != self.trade_flags.all_set():
            raise ValueError("can_close n'est pas le ET des cinq indicateurs : état incohérent")
        return self
