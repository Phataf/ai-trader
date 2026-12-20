"""Séances simulées en consultation : un répertoire fixé par la configuration, jamais par la requête.

``config/ui/simulations.yaml`` (sans secret) nomme le répertoire, relatif à la racine du dépôt, et ses limites.
Fichier absent : aucun répertoire, aucune séance ; fichier invalide : l'API ne démarre pas. ``research/`` (simulations
du cadrage) n'est jamais un répertoire de séances.

Lecture : seuls les ``*.json`` à plat, de nom sûr et de taille bornée ; dans l'ordre des noms, au plus ``max_files``,
les suivants comptés « non lus ». Chaque fichier est revalidé : en-tête « session simulée » (``HEADER`` du laboratoire,
une seule source), provenance ``SIMULATED``, champs exacts, cohérence du compte rendu, puis réécriture identique octet
pour octet (``to_json``) : un chiffre changé à la main est refusé. Un refus montre le nom et un code, jamais un chiffre.
Rien n'est écrit, rien n'est suivi hors du répertoire (ni lien, ni sous-dossier).
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path, PurePosixPath
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from traderia.api.schemas import (
    Availability,
    RefusedFileView,
    RuleCountView,
    SimulatedSessionView,
    SimulatedTradeView,
    SimulationRefusal,
    StrategyRefView,
)
from traderia.config.loading import ConfigError, read_yaml
from traderia.core.contracts import DataOrigin, Side
from traderia.core.contracts.market import Timeframe
from traderia.lab.simulated_session import (
    HEADER,
    LIMITS,
    ClosedTrade,
    SessionRecord,
    SimulatedSessionError,
    max_drawdown_r,
    to_json,
)

DEFAULT_SIMULATIONS_PATH: Final = Path("config/ui/simulations.yaml")
NO_DIRECTORY: Final = "aucun répertoire configuré"
MIN_FILE_BYTES: Final = 1024
MAX_FILE_BYTES: Final = 1_048_576
MAX_FILES: Final = 500
_KEYS: Final = frozenset({"sessions_dir", "max_file_bytes", "max_files"})
_DIR_PATTERN: Final = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]*(/[A-Za-z0-9_][A-Za-z0-9._-]*)*$")
_FILE_PATTERN: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,122}\.json$")
_FORBIDDEN_ROOTS: Final = frozenset({"research", "config", "src", "tests", "docs", "schemas", "vault", "ui"})


@dataclass(frozen=True, slots=True)
class SimulationsPolicy:
    sessions_dir: Path
    max_file_bytes: int
    max_files: int


def _bounded(path: Path, data: dict[str, object], key: str, low: int, high: int) -> int:
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ConfigError(f"{path} : {key} doit être un entier entre {low} et {high}")
    return value


def load_simulations_policy(path: Path = DEFAULT_SIMULATIONS_PATH) -> SimulationsPolicy | None:
    """Politique de lecture ; ``None`` si le fichier est absent ; ``ConfigError`` s'il est invalide."""
    if not path.exists():
        return None
    data = read_yaml(path)
    if set(data) != _KEYS:
        raise ConfigError(f"{path} : champs attendus exactement {sorted(_KEYS)}")
    directory = data["sessions_dir"]
    if not isinstance(directory, str) or not _DIR_PATTERN.fullmatch(directory):
        raise ConfigError(f"{path} : sessions_dir doit être un chemin relatif simple, sans lecteur ni remontée")
    parts = PurePosixPath(directory).parts
    if ".." in parts or "." in parts or parts[0] in _FORBIDDEN_ROOTS:
        raise ConfigError(f"{path} : sessions_dir ne peut ni remonter ni viser {sorted(_FORBIDDEN_ROOTS)}")
    return SimulationsPolicy(
        sessions_dir=Path(*parts),
        max_file_bytes=_bounded(path, data, "max_file_bytes", MIN_FILE_BYTES, MAX_FILE_BYTES),
        max_files=_bounded(path, data, "max_files", 1, MAX_FILES),
    )


# --- revalidation d'un fichier ------------------------------------------------------------------------------------


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


class _StrategyIn(_Strict):
    strategy_id: str
    version: str


class _TradeIn(_Strict):
    strategy_id: str
    side: Literal["BUY", "SELL"]
    opened_at: str
    closed_at: str
    entry: str
    stop: str
    target: str
    exit: str
    exit_reason: Literal["STOP", "TARGET"]
    volume_lots: str
    r_multiple: str


class _SessionIn(_Strict):
    header: str
    data_origin: str
    seed: int
    symbol: str
    timeframe: Timeframe
    bar_count: int
    strategies: list[_StrategyIn]
    intents: int
    signed: int
    sent: int
    refusals: dict[str, int]
    trades: list[_TradeIn]
    open_positions: int
    max_drawdown_r: str
    limits: list[str]


class _RefusedError(Exception):
    def __init__(self, reason: SimulationRefusal) -> None:
        super().__init__(reason.value)
        self.reason = reason


def _record(session: _SessionIn) -> SessionRecord:
    trades = tuple(
        ClosedTrade(
            strategy_id=t.strategy_id,
            side=Side(t.side),
            opened_at=datetime.fromisoformat(t.opened_at),
            closed_at=datetime.fromisoformat(t.closed_at),
            entry=Decimal(t.entry),
            stop=Decimal(t.stop),
            target=Decimal(t.target),
            exit=Decimal(t.exit),
            exit_reason=t.exit_reason,
            volume_lots=Decimal(t.volume_lots),
        )
        for t in session.trades
    )
    return SessionRecord(
        data_origin=DataOrigin(session.data_origin),
        seed=session.seed,
        symbol=session.symbol,
        timeframe=session.timeframe,
        bar_count=session.bar_count,
        strategies=tuple((s.strategy_id, s.version) for s in session.strategies),
        intents=session.intents,
        signed=session.signed,
        sent=session.sent,
        refusals=tuple(session.refusals.items()),
        trades=trades,
        open_positions=session.open_positions,
    )


def _view(name: str, record: SessionRecord) -> SimulatedSessionView:
    total = sum((t.r_multiple for t in record.trades), Decimal(0))
    return SimulatedSessionView(
        file=name,
        header=HEADER,
        data_origin="SIMULATED",
        seed=record.seed,
        symbol=record.symbol,
        timeframe=record.timeframe,
        bar_count=record.bar_count,
        strategies=tuple(StrategyRefView(strategy_id=s, version=v) for s, v in record.strategies),
        intents=record.intents,
        signed=record.signed,
        sent=record.sent,
        refusals=tuple(RuleCountView(rule=rule, count=count) for rule, count in record.refusals),
        trades=tuple(
            SimulatedTradeView(
                strategy_id=t.strategy_id,
                side="BUY" if t.side is Side.BUY else "SELL",
                opened_at=t.opened_at,
                closed_at=t.closed_at,
                exit_reason=t.exit_reason,
                r_multiple=str(t.r_multiple),
            )
            for t in record.trades
        ),
        trade_count=len(record.trades),
        total_r=f"{total:.2f}",
        max_drawdown_r=str(max_drawdown_r(record.trades)),
        open_positions=record.open_positions,
        limits=LIMITS,
    )


def revalidate(name: str, raw: bytes) -> SimulatedSessionView:
    """Séance revalidée, ou ``_RefusedError`` avec son code. Aucune exception non typée ne sort."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise _RefusedError(SimulationRefusal.NOT_UTF8) from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise _RefusedError(SimulationRefusal.NOT_JSON) from None
    if not isinstance(data, dict):
        raise _RefusedError(SimulationRefusal.INVALID)
    if data.get("header") != HEADER:
        raise _RefusedError(SimulationRefusal.NOT_SIMULATED_HEADER)
    if data.get("data_origin") != DataOrigin.SIMULATED.value:
        raise _RefusedError(SimulationRefusal.NOT_SIMULATED_ORIGIN)
    try:
        record = _record(_SessionIn.model_validate(data))
    except (ValidationError, SimulatedSessionError, ValueError, InvalidOperation):
        raise _RefusedError(SimulationRefusal.INVALID) from None
    if to_json(record) != text:
        raise _RefusedError(SimulationRefusal.INCONSISTENT)
    try:
        return _view(name, record)
    except ValidationError:
        raise _RefusedError(SimulationRefusal.INVALID) from None


# --- lecture du répertoire ----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SimulationsRead:
    availability: Availability
    sessions: tuple[SimulatedSessionView, ...]
    refused: tuple[RefusedFileView, ...]
    unread_files: int
    ignored_entries: int


_NOTHING: Final = SimulationsRead(Availability.NOT_DEPLOYED, (), (), 0, 0)


class SimulationsReader:
    """Lit le répertoire configuré à chaque appel ; ``shown_as`` est le nom affiché, jamais un chemin absolu."""

    def __init__(self, policy: SimulationsPolicy, *, shown_as: str | None = None) -> None:
        self.policy = policy
        self.shown_as = shown_as if shown_as is not None else policy.sessions_dir.as_posix()

    def _one(self, entry: os.DirEntry[str]) -> SimulatedSessionView | RefusedFileView:
        try:
            if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                return RefusedFileView(file=entry.name, reason=SimulationRefusal.NOT_REGULAR)
            if entry.stat(follow_symlinks=False).st_size > self.policy.max_file_bytes:
                return RefusedFileView(file=entry.name, reason=SimulationRefusal.TOO_LARGE)
            with open(entry.path, "rb") as handle:
                raw = handle.read(self.policy.max_file_bytes + 1)
        except OSError:
            return RefusedFileView(file=entry.name, reason=SimulationRefusal.UNREADABLE)
        if len(raw) > self.policy.max_file_bytes:
            return RefusedFileView(file=entry.name, reason=SimulationRefusal.TOO_LARGE)
        try:
            return revalidate(entry.name, raw)
        except _RefusedError as refused:
            return RefusedFileView(file=entry.name, reason=refused.reason)

    def read(self) -> SimulationsRead:
        root = self.policy.sessions_dir
        try:
            if not root.exists() and not root.is_symlink():
                return _NOTHING
            if root.is_symlink() or not root.is_dir():
                return SimulationsRead(Availability.UNAVAILABLE, (), (), 0, 0)
            with os.scandir(root) as listing:
                entries = sorted(listing, key=lambda e: e.name)
        except OSError:
            return SimulationsRead(Availability.UNAVAILABLE, (), (), 0, 0)
        candidates = [e for e in entries if e.name.endswith(".json") and not e.name.startswith(".")]
        ignored = len(entries) - len(candidates)
        sessions: list[SimulatedSessionView] = []
        refused: list[RefusedFileView] = []
        for entry in candidates[: self.policy.max_files]:
            if not _FILE_PATTERN.fullmatch(entry.name):
                refused.append(RefusedFileView(file=None, reason=SimulationRefusal.BAD_NAME))
                continue
            result = self._one(entry)
            if isinstance(result, SimulatedSessionView):
                sessions.append(result)
            else:
                refused.append(result)
        unread = max(0, len(candidates) - self.policy.max_files)
        return SimulationsRead(Availability.AVAILABLE, tuple(sessions), tuple(refused), unread, ignored)


__all__ = [
    "DEFAULT_SIMULATIONS_PATH",
    "NO_DIRECTORY",
    "SimulationsPolicy",
    "SimulationsRead",
    "SimulationsReader",
    "load_simulations_policy",
    "revalidate",
]
