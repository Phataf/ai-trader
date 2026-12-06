"""Protocole de fichiers entre le connecteur Python et le gardien MQL5 (dossier Common\\Files du terminal).

Fichiers, un jeu par compte (<login> = numéro de compte) :
- traderia_<login>_heartbeat.json : écrit par le connecteur toutes les 5 secondes ;
- traderia_<login>_lock.json : écrit par le connecteur ou par le gardien quand un arrêt d'urgence est actif ;
- traderia_<login>_guardian.json : écrit par le gardien toutes les secondes (état, actions, événements) ;
- traderia_calendar_<YYYYMMDD>.json : export du calendrier économique par le gardien.
Écriture atomique : fichier temporaire puis renommage. Encodage UTF-8, JSON compact.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field

from .base import ContractModel, ShortText, UtcDatetime
from .enums import KillSwitchLevel

PROTOCOL_VERSION = 1


class Heartbeat(ContractModel):
    protocol: Literal[1] = 1
    login: Annotated[int, Field(gt=0)]
    seq: Annotated[int, Field(ge=0)]
    written_at_utc: UtcDatetime
    connector_state: Literal["STARTING", "CONNECTED", "DEGRADED", "PAUSED", "STOPPING"]
    kill_level: KillSwitchLevel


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


class GuardianStatus(ContractModel):
    protocol: Literal[1] = 1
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
    events: tuple[GuardianEvent, ...] = ()
