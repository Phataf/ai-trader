"""Lecture unique et bornée de l'historique de barres EURUSD du compte de démo A (HISTO-XM, fiche v2.6) :
``uv run --no-sync python -m traderia.mt5.histo_launch``.

Il vit dans le connecteur, parce que seul le connecteur importe MetaTrader5 ; aucune commande ``traderia`` ne l'appelle.
Le propriétaire le lance lui-même, par l'enveloppe ``ops/windows/histo-launch.ps1``, jamais un service ni une tâche
planifiée. **Chaque exécution demande sa confirmation écrite, qui cite la fiche, le SHA et les deux champs de l'écart.**

Ordre, sans exception :

1. **arguments** : forme des deux champs de l'écart du serveur, recopiés du constat de D12 ; un défaut est refusé avant
   le verrou, sans rien toucher ;
2. **verrou des lectures MT5** (``traderia.mt5.read_lock``), avant tout geste sur le terminal ou le disque ; rendu en
   dernier, dans tous les cas ;
3. **dossier de sortie** : ``C:\\TraderIA\\histo\\<date UTC>``, racine fixe ; refusé s'il existe, s'il sort de la racine
   une fois résolu, ou s'il est dans un dépôt git ;
4. **paliers de l'observation**, comme D12 : poste (console non élevée, exclusion mutuelle, relue juste avant et juste
   après ``initialize``), terminal, compte ; le palier des engagements ne lit rien ;
5. **symbole** : ``symbol_info`` une fois, pour le nom exact et ``digits`` ;
6. **barres** : un seul ``copy_rates_from_pos`` par unité, à partir de la position 1 (la barre en formation n'est jamais
   lue), sans relance ; tout est contrôlé en mémoire avant d'écrire ;
7. **écriture** : les CSV, puis ``manifest.json`` en dernier ; sans manifeste, rien n'est importable ;
8. ``shutdown``, puis le verrou.

M15 est requise : absente, tout est refusé. M1 est facultative : si le terminal ne rend rien, elle manque au manifeste
et le rapport le dit. Une barre incohérente, dans l'une ou l'autre, refuse tout.

**Valeur brute.** Les heures des barres sont celles du serveur, seulement mises en forme, en arithmétique UTC : le
fuseau du poste n'est jamais lu, rien n'est converti et aucun écart n'est calculé. La conversion se fait à l'import.

**Débit.** Chaque appel de barres passe par la catégorie ``HISTORY``. Les seaux du limiteur démarrent vides : un appel
peut attendre un jeton, moins d'une seconde, avant d'avoir lieu. Au-delà de ``MAX_PACING_SECONDS``, c'est un
dépassement : refus nommé, sans attente ni appel.

Le rapport, un JSON sur la sortie standard, et le manifeste sont construits par liste blanche : aucun prix, aucun
montant, aucun numéro de compte ni serveur. Avec un paquet simulé, le manifeste porte ``SIMULATED`` et des étiquettes
``sim-…`` : jamais celles d'un compte de démo.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import math
import os
import re
import sys
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path, PureWindowsPath
from typing import Any, Final, SupportsFloat

import structlog
from pydantic import ValidationError

from traderia.config import ConfigError, read_yaml
from traderia.core.contracts import RateLimitPolicy
from traderia.core.contracts.enums import DataOrigin, RequestCategory
from traderia.core.ports import Clock, SystemClock
from traderia.observability.logging import configure_logging

from .accounts import DemoAccountConfig, load_demo_accounts
from .adapter import TIMEFRAME_CODES
from .d12_launch import (
    D12_MODULE,
    D12_WRAPPER_SCRIPT,
    HISTO_MODULE,
    HISTO_WRAPPER_SCRIPT,
    OBSERVATION_LAUNCH_MODULE,
    OBSERVATION_LAUNCH_SCRIPT,
    OBSERVATION_LOOP_SCRIPT,
    POWERSHELL_IMAGES,
    ForbiddenCallError,
)
from .host import HostUnreadableError, LocalMachine
from .observation import OBSERVED_ACCOUNT, Machine, Observation, ObservationStoppedError
from .official import OfficialModuleUnavailableError, is_official_module, load_official_module
from .process_lines import ProcessLine, process_lines
from .rate_limit import RateLimiter
from .read_lock import ReadLockRefusedError, held

__all__ = ["HISTO_MODULE", "HISTO_WRAPPER_SCRIPT", "POWERSHELL_IMAGES", "main"]

_log = structlog.get_logger(__name__)

ACCOUNTS: Final = Path("config/demo/accounts.yaml")
COMPLIANCE: Final = Path("config/compliance.yaml")
ROOT: Final = Path("C:/TraderIA/histo")
REPOSITORY: Final = Path(__file__).resolve().parents[3]

SYMBOL: Final = "EURUSD"
FIRST_POSITION: Final = 1  # la position 0 est la barre en formation
DEFAULT_MAX_BARS_IN_CHART: Final = 100_000
"""Valeur par défaut de « Max bars in chart », jamais modifiée (H-HISTO-01) : le terminal rend au plus ce nombre de
barres par unité, barre en formation comprise. Au-delà, il peut en rendre moins ou rien."""
BARS_PER_UNIT: Final = DEFAULT_MAX_BARS_IN_CHART - FIRST_POSITION  # positions 1 à 99 999
UNITS: Final = (("M15", BARS_PER_UNIT), ("M1", BARS_PER_UNIT))
REQUIRED_UNIT: Final = "M15"
MAX_PACING_SECONDS: Final = 1.0
MAX_DIGITS: Final = 10

MT5_FUNCTIONS: Final = (
    "initialize",
    "last_error",
    "terminal_info",
    "account_info",
    "symbol_info",
    "copy_rates_from_pos",
    "shutdown",
)
"""Seules fonctions du paquet que HISTO-XM appelle : aucun ordre, aucune position, aucun historique de transactions."""

WRITE_TIER: Final = "écriture"
MANIFEST_NAME: Final = "manifest.json"
MANIFEST_VERSION: Final = "1"
MODULE_VERSION: Final = "1.0.0"
CSV_HEADER: Final = "datetime,open,high,low,close,tick_volume,spread,real_volume"
LABELS: Final = {
    DataOrigin.XM_DEMO: (OBSERVED_ACCOUNT, "xm-demo-bid"),
    DataOrigin.SIMULATED: ("sim-histo-a", "sim-histo-bid"),
}
"""Étiquettes du compte et de la source de prix, selon la provenance (règle de l'importeur)."""

QUARTER_HOUR_SECONDS: Final = 900
_OFFSET: Final = re.compile(r"[+-]?[0-9]{1,5}")
_INSTANT: Final = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?Z")
_LAST_SECOND: Final = 253_402_300_800  # 10000-01-01 : au-delà, aucune date
_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_MILLISECOND: Final = timedelta(milliseconds=1)

SCOPE: Final = (
    "historique de barres EURUSD du compte de démo A, lecture unique : ne vaut ni pour un autre compte, ni comme "
    "mesure de spread, ni comme mesure générale de XM"
)
NOTES: Final = (
    "heures du serveur, brutes : aucune conversion, aucun écart calculé ; la base horaire se prouve à l'import",
    "écart du serveur et date de sa mesure : recopiés des arguments, jamais lus dans le rapport de D12",
    "returned inférieur à requested : le terminal a rendu moins de barres ; aucune relance",
)

type Report = dict[str, object]


class _RefusedError(Exception):
    def __init__(self, *reasons: str) -> None:
        super().__init__(*reasons)
        self.reasons = reasons


class Gate:
    """Le module derrière la liste blanche ``MT5_FUNCTIONS`` : toute autre fonction lève ``ForbiddenCallError`` sans
    jamais demander quoi que ce soit au module."""

    __slots__ = ("_module", "called")

    def __init__(self, module: object) -> None:
        self._module = module
        self.called: list[str] = []

    def __getattr__(self, name: str) -> Callable[..., Any]:
        if name.startswith("__") or name in Gate.__slots__:
            raise AttributeError(name)
        if name not in MT5_FUNCTIONS:

            def refused(*_args: object, **_kwargs: object) -> Any:
                raise ForbiddenCallError(name)

            return refused
        original = getattr(self._module, name)

        def call(*args: Any, **kwargs: Any) -> Any:
            self.called.append(name)
            return original(*args, **kwargs)

        return call


# --- arguments : les deux champs de l'écart --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Offset:
    seconds: int
    measured_at: str  # recopié tel quel dans le manifeste


def parse_offset(seconds: str | None, measured_at: str | None, now: datetime) -> Offset:
    """Forme seulement : entier multiple de 900 ; instant ISO en Z, antérieur au lancement. Rien n'est calculé."""
    if seconds is None or measured_at is None:
        raise _RefusedError("OFFSET_MISSING")
    if _OFFSET.fullmatch(seconds) is None or int(seconds) % QUARTER_HOUR_SECONDS:
        raise _RefusedError("OFFSET_INVALID")
    if _INSTANT.fullmatch(measured_at) is None:
        raise _RefusedError("OFFSET_MEASURED_AT_INVALID")
    try:
        instant = datetime.fromisoformat(measured_at)
    except ValueError:
        raise _RefusedError("OFFSET_MEASURED_AT_INVALID") from None
    if instant >= now:
        raise _RefusedError("OFFSET_MEASURED_AT_NOT_PAST")
    return Offset(int(seconds), measured_at)


# --- exclusion mutuelle ----------------------------------------------------------------------------------------------


def exclusion_reasons(lines: Sequence[ProcessLine], own_pid: int) -> tuple[str, ...]:
    """Motifs qui interdisent HISTO-XM (fiche, § 6), triés ; aucun : la voie est libre.

    - ``OBSERVATION_RUNNING`` : un PowerShell nomme la boucle ou un lanceur d'observation (A, B ou C) ;
    - ``OBSERVATION_LAUNCHER_RUNNING`` : un processus nomme le module du lanceur d'observation ;
    - ``D12_RUNNING`` : un processus nomme le module de D12, ou un PowerShell nomme son enveloppe ;
    - ``POWERSHELL_UNREADABLE`` : la ligne d'un PowerShell ne se lit pas ;
    - ``PROJECT_PYTHON_RUNNING`` : un autre Python du projet (sa ligne nomme ``traderia``, ou son image est sous la
      racine du dépôt), ou un Python dont la ligne ne se lit pas.

    Son propre processus n'est jamais compté, ni ceux qui nomment ``HISTO_MODULE`` : le relais ``python.exe`` de
    l'environnement et ``uv`` en sont les parents, et un second HISTO-XM est exclu par le verrou.
    """
    reasons: set[str] = set()
    for found in lines:
        if found.pid == own_pid:
            continue
        image = PureWindowsPath(found.image)
        name = image.name.lower()
        powershell = name in POWERSHELL_IMAGES
        python = name.startswith("python") and name.endswith(".exe")
        if found.command_line is None:
            if powershell:
                reasons.add("POWERSHELL_UNREADABLE")
            if python:
                reasons.add("PROJECT_PYTHON_RUNNING")
            continue
        line = found.command_line.lower()
        if powershell and (OBSERVATION_LOOP_SCRIPT in line or OBSERVATION_LAUNCH_SCRIPT in line):
            reasons.add("OBSERVATION_RUNNING")
        launcher, d12 = OBSERVATION_LAUNCH_MODULE in line, D12_MODULE in line
        if launcher:
            reasons.add("OBSERVATION_LAUNCHER_RUNNING")
        if d12 or (powershell and D12_WRAPPER_SCRIPT in line):
            reasons.add("D12_RUNNING")
        ours = "traderia" in line or image.is_relative_to(PureWindowsPath(REPOSITORY))
        if python and ours and not (launcher or d12 or HISTO_MODULE in line):
            reasons.add("PROJECT_PYTHON_RUNNING")
    return tuple(sorted(reasons))


def console_elevated() -> bool:
    """Ce processus a-t-il les droits d'administrateur ? Lecture seule ; Windows seulement."""
    if sys.platform == "win32":
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    raise HostUnreadableError("élévation : Windows seulement")


class HistoObservation(Observation):
    """Le rattachement de l'observation, sans le palier « engagements », avec la console et l'exclusion au poste."""

    def __init__(
        self,
        gate: Gate,
        config: DemoAccountConfig,
        limiter: RateLimiter,
        *,
        machine: Machine,
        clock: Clock,
        processes: Callable[[], Sequence[ProcessLine]],
        elevated: Callable[[], bool],
        own_pid: int,
        official: bool,
    ) -> None:
        super().__init__(gate, config, limiter, machine=machine, clock=clock, history_baseline=False)
        self._official = official  # la porte cache le module : la provenance se lit sur le module lui-même
        self._processes = processes
        self._elevated = elevated
        self._own_pid = own_pid

    def _check_machine(self) -> None:
        """Poste de l'observation, puis console et table des processus : juste avant ``initialize``, et de nouveau
        après."""
        super()._check_machine()
        reasons = (*self._console_reasons(), *self._process_reasons())
        if reasons:
            raise ObservationStoppedError(*reasons)

    def _console_reasons(self) -> tuple[str, ...]:
        try:
            return ("CONSOLE_ELEVATED",) if self._elevated() else ()
        except HostUnreadableError:
            return ("ELEVATION_UNREADABLE",)

    def _process_reasons(self) -> tuple[str, ...]:
        try:
            return exclusion_reasons(self._processes(), self._own_pid)
        except HostUnreadableError:
            return ("PROCESSES_UNREADABLE",)

    def _commitments_tier(self) -> None:
        """HISTO-XM ne lit ni positions ni ordres : ce palier ne fait aucun appel."""


# --- barres : contrôle et mise en forme, en mémoire ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BarTable:
    """Un CSV prêt à écrire."""

    content: bytes
    count: int
    first_bar: str
    last_bar: str


def server_text(seconds: int) -> str:
    """Heure brute du serveur, mise en forme sans fuseau du poste ni conversion."""
    return datetime.fromtimestamp(seconds, tz=UTC).strftime("%Y-%m-%d %H:%M:%S")


def format_bars(rows: Iterable[Any], digits: int) -> BarTable:
    """Contrôle chaque barre et rend le CSV ; la première barre en défaut lève un refus nommé."""
    times: list[int] = []
    lines = [CSV_HEADER]
    for row in rows:
        moment = _whole(row, "time")
        if not 0 < moment < _LAST_SECOND:
            raise _RefusedError("BARS_FIELD_INVALID")
        if times and moment <= times[-1]:
            raise _RefusedError("BARS_DUPLICATE_TIME" if moment == times[-1] else "BARS_NOT_INCREASING")
        opened, high, low, closed = (_price(row, name, digits) for name in ("open", "high", "low", "close"))
        if low > min(opened, closed) or high < max(opened, closed):
            raise _RefusedError("BARS_OHLC_INCOHERENT")
        volumes = [_whole(row, name) for name in ("tick_volume", "spread", "real_volume")]
        if min(volumes) < 0:
            raise _RefusedError("BARS_FIELD_INVALID")
        times.append(moment)
        prices = (f"{value:.{digits}f}" for value in (opened, high, low, closed))
        lines.append(",".join((server_text(moment), *prices, *map(str, volumes))))
    if not times:
        raise _RefusedError("HISTORY_UNAVAILABLE")
    content = ("\n".join(lines) + "\n").encode("utf-8")
    return BarTable(content, len(times), server_text(times[0]), server_text(times[-1]))


def _field(row: Any, name: str) -> object:
    try:
        return row[name]
    except (KeyError, IndexError, TypeError, ValueError):
        raise _RefusedError("BARS_FIELD_INVALID") from None


def _index(value: object) -> int | None:
    """Entier brut (Python ou NumPy), jamais un booléen ni un nombre décimal ; sinon ``None``."""
    if isinstance(value, bool) or not hasattr(value, "__index__"):
        return None
    return int(value.__index__())


def _whole(row: Any, name: str) -> int:
    value = _index(_field(row, name))
    if value is None:
        raise _RefusedError("BARS_FIELD_INVALID")
    return value


def _price(row: Any, name: str, digits: int) -> Decimal:
    """Prix à ``digits`` décimales ; un écart de plus de 10^-(digits+3) avant l'arrondi est refusé."""
    raw = _field(row, name)
    if isinstance(raw, bool | str) or not isinstance(raw, SupportsFloat):
        raise _RefusedError("BARS_FIELD_INVALID")
    number = float(raw)
    if not math.isfinite(number) or number <= 0:
        raise _RefusedError("BARS_FIELD_INVALID")
    exact = Decimal(number)
    rounded = exact.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_EVEN)
    if abs(exact - rounded) > Decimal(1).scaleb(-(digits + 3)):
        raise _RefusedError("BARS_PRICE_OFF_DIGITS")
    return rounded


# --- lecture ---------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FileEntry:
    """Une entrée de ``files`` du manifeste : ses 8 clés, dans l'ordre."""

    timeframe: str
    path: str
    sha256: str
    requested: int
    returned: int
    first_bar: str
    last_bar: str
    window_ms: tuple[int, int]


class History:
    """Les lectures de la fiche (§ 3), chacune une seule fois, derrière le limiteur."""

    def __init__(self, gate: Gate, limiter: RateLimiter, clock: Clock) -> None:
        self._gate = gate
        self._limiter = limiter
        self._clock = clock
        self.files: list[tuple[FileEntry, bytes]] = []
        self.not_read: list[Report] = []

    def digits(self) -> int:
        self._limiter.acquire(RequestCategory.INFO)
        info = self._gate.symbol_info(SYMBOL)
        if info is None:
            raise _RefusedError("SYMBOL_UNKNOWN")
        if getattr(info, "name", None) != SYMBOL:
            raise _RefusedError("SYMBOL_NAME_MISMATCH")
        digits = _index(getattr(info, "digits", None))
        if digits is None or not 0 <= digits <= MAX_DIGITS:
            raise _RefusedError("DIGITS_INVALID")
        return digits

    def read(self, digits: int) -> None:
        for timeframe, requested in UNITS:
            self._unit(timeframe, requested, digits)

    def _unit(self, timeframe: str, requested: int, digits: int) -> None:
        if self._limiter.wait_seconds(RequestCategory.HISTORY) > MAX_PACING_SECONDS:
            raise _RefusedError("HISTORY_RATE_EXCEEDED")
        self._limiter.acquire(RequestCategory.HISTORY)
        before = self._clock.now()
        rows = self._gate.copy_rates_from_pos(SYMBOL, TIMEFRAME_CODES[timeframe], FIRST_POSITION, requested)
        window = (_ms(before), _ms(self._clock.now()))
        if rows is None or len(rows) == 0:
            code = _error_code(self._gate)  # une fois, tout de suite ; aucun second appel de barres
            self.not_read.append(
                {"timeframe": timeframe, "requested": requested, "returned": 0, "last_error_code": code}
            )
            if timeframe == REQUIRED_UNIT:
                raise _RefusedError("HISTORY_UNAVAILABLE")
            return
        if len(rows) > requested:
            raise _RefusedError("BARS_MORE_THAN_REQUESTED")
        table = format_bars(rows, digits)
        entry = FileEntry(
            timeframe=timeframe,
            path=f"{SYMBOL}_{timeframe}.csv",
            sha256=hashlib.sha256(table.content).hexdigest(),
            requested=requested,
            returned=table.count,
            first_bar=table.first_bar,
            last_bar=table.last_bar,
            window_ms=window,
        )
        self.files.append((entry, table.content))


def _ms(instant: datetime) -> int:
    return (instant - _EPOCH) // _MILLISECOND


def _error_code(gate: Gate) -> int | None:
    """Code entier de ``last_error``, jamais son message."""
    try:
        error = gate.last_error()
    except Exception as exc:
        _log.error("histo.last_error_failed", error=type(exc).__name__)
        return None
    return _index(error[0]) if isinstance(error, tuple) and len(error) == 2 else None


# --- écriture --------------------------------------------------------------------------------------------------------


def destination(now: datetime) -> Path:
    """``ROOT/<date UTC>``, contrôlé sans rien créer : résolu sous la racine écrite ici, hors de tout dépôt, neuf."""
    folder = ROOT / f"{now.astimezone(UTC):%Y-%m-%d}"
    try:
        resolved = folder.resolve()
        if resolved != folder:
            raise _RefusedError("DESTINATION_OUTSIDE_ROOT")
        if resolved.is_relative_to(REPOSITORY) or any((parent / ".git").exists() for parent in resolved.parents):
            raise _RefusedError("DESTINATION_IN_REPOSITORY")
        if os.path.lexists(folder):
            raise _RefusedError("DESTINATION_EXISTS")
    except OSError:
        raise _RefusedError("DESTINATION_UNREADABLE") from None
    return folder


def write_new(path: Path, content: bytes) -> None:
    """Écrit un fichier qui n'existait pas ; n'écrase jamais."""
    with path.open("xb") as stream:
        stream.write(content)


def manifest(origin: DataOrigin, digits: int, offset: Offset, files: Sequence[FileEntry]) -> Report:
    """Les 13 clés du manifeste, et aucune autre."""
    account_ref, price_source = LABELS[origin]
    return {
        "manifest_version": MANIFEST_VERSION,
        "module": HISTO_MODULE,
        "module_version": MODULE_VERSION,
        "data_origin": origin.value,
        "symbol": SYMBOL,
        "digits": digits,
        "result": "OK",
        "account_ref": account_ref,
        "price_source": price_source,
        "forming_bar_excluded": True,
        "server_utc_offset_seconds": offset.seconds,
        "server_offset_measured_at": offset.measured_at,
        "files": [_entry(entry) for entry in files],
    }


def _entry(entry: FileEntry) -> Report:
    return asdict(entry) | {"window_ms": list(entry.window_ms)}


def publish(folder: Path, files: Sequence[tuple[FileEntry, bytes]], document: Report) -> str:
    """Crée le dossier, écrit les CSV puis le manifeste ; rend l'empreinte du manifeste."""
    folder.parent.mkdir(parents=True, exist_ok=True)
    try:
        folder.mkdir()
    except FileExistsError:
        raise _RefusedError("DESTINATION_EXISTS") from None
    for entry, content in files:
        write_new(folder / entry.path, content)
    text = (json.dumps(document, ensure_ascii=True, indent=2, allow_nan=False) + "\n").encode("ascii")
    write_new(folder / MANIFEST_NAME, text)
    return hashlib.sha256(text).hexdigest()


# --- lanceur ---------------------------------------------------------------------------------------------------------


def local_machine() -> LocalMachine:
    return LocalMachine()


def local_processes() -> tuple[ProcessLine, ...]:
    return process_lines()


def own_pid() -> int:
    return os.getpid()


def build_limiter(policy: RateLimitPolicy) -> RateLimiter:
    """Débits du Compliance Engine, sans journal de budget."""
    return RateLimiter(policy, monotonic=time.monotonic, sleep=time.sleep)


def _clock() -> Clock:
    return SystemClock()


def _configuration(accounts: Path, compliance: Path) -> tuple[DemoAccountConfig, RateLimitPolicy]:
    """Le fichier des comptes ne porte que ``xm-demo-a``, comme pour D12."""
    try:
        known = load_demo_accounts(accounts)
        if set(known) != {OBSERVED_ACCOUNT}:
            raise _RefusedError("ACCOUNTS_NOT_ONLY_A")
        config = known[OBSERVED_ACCOUNT].require_filled()
        policy = RateLimitPolicy.model_validate(read_yaml(compliance)["compliance"])
    except (ConfigError, ValidationError, KeyError, TypeError):
        raise _RefusedError("CONFIGURATION_REFUSED") from None
    return config, policy


def _step[R](tier: str, action: Callable[[], R]) -> R:
    """Une étape après le rattachement ; toute erreur devient un refus nommé, sans jamais citer l'erreur d'origine."""
    try:
        return action()
    except _RefusedError as refused:
        reasons = refused.reasons
    except ForbiddenCallError:
        reasons = ("FORBIDDEN_CALL",)
    except Exception as exc:
        _log.error("histo.step_failed", tier=tier, error=type(exc).__name__)
        reasons = ("WRITE_FAILED",) if tier == WRITE_TIER and isinstance(exc, OSError) else ("UNEXPECTED_FAILURE",)
    raise ObservationStoppedError(*reasons, tier=tier)  # hors du ``except`` : l'erreur d'origine ne suit pas


def _base() -> Report:
    return {"data_origin": None, "account": "compte de démo A", "scope": SCOPE, "notes": list(NOTES)}


def _progress(gate: Gate | None, observation: Observation | None) -> Report:
    progress = None if observation is None else observation.progress
    return {
        "mt5_called": gate is not None and "initialize" in gate.called,
        "attached": progress is not None and progress.attached,
        "account_checked": progress is not None and progress.account_checked,
    }


def _refusal(*reasons: str) -> Report:
    """Refus avant toute lecture."""
    return _base() | {"result": "refus", "palier": None, "reasons": list(reasons)} | _progress(None, None)


def _read(offset: Offset, launched_at: datetime, accounts: Path, compliance: Path) -> tuple[int, Report]:
    base = _base()
    gate: Gate | None = None
    observation: HistoObservation | None = None
    history: History | None = None
    try:
        folder = destination(launched_at)
        config, policy = _configuration(accounts, compliance)
        try:
            module = load_official_module()
        except OfficialModuleUnavailableError:
            raise _RefusedError("OFFICIAL_PACKAGE_UNAVAILABLE") from None
        official = is_official_module(module)
        origin = DataOrigin.XM_DEMO if official else DataOrigin.SIMULATED
        base["data_origin"] = origin.value
        gate = Gate(module)
        limiter = build_limiter(policy)
        clock = _clock()
        observation = HistoObservation(
            gate,
            config,
            limiter,
            machine=local_machine(),
            clock=clock,
            processes=local_processes,
            elevated=console_elevated,
            own_pid=own_pid(),
            official=official,
        )
        history = read = History(gate, limiter, clock)
        try:
            observation.open()
            digits = _step("symbole", read.digits)
            _step("barres", lambda: read.read(digits))
            entries = [entry for entry, _ in read.files]
            document = manifest(origin, digits, offset, entries)
            digest = _step(WRITE_TIER, lambda: publish(folder, read.files, document))
        finally:
            observation.close()
    except (_RefusedError, ObservationStoppedError) as stopped:
        report: Report = base | {"result": "refus", "palier": None, "reasons": list(stopped.reasons)}
        if isinstance(stopped, ObservationStoppedError):
            report["palier"] = stopped.tier
            if stopped.initialize_failed:  # entier brut ou null, jamais interprété ici
                report["attach_error_code"] = stopped.attach_error_code
        if history is not None and history.not_read:
            report["not_read"] = history.not_read
        return 1, report | _progress(gate, observation)
    return 0, base | {
        "result": "publié",
        "symbol": SYMBOL,
        "digits": digits,
        "folder": folder.name,
        "manifest_sha256": digest,
        "files": [_entry(entry) for entry in entries],
        "not_read": read.not_read,
    } | _progress(gate, observation)


def _locked(offset: Offset, launched_at: datetime, accounts: Path, compliance: Path) -> tuple[int, Report]:
    """La lecture sous le verrou des lectures ; un refus du verrou ne lit rien et ne regarde pas le disque."""
    try:
        with held():
            code, report = _read(offset, launched_at, accounts, compliance)
    except ReadLockRefusedError as refused:
        return 1, _refusal(refused.reason)
    return code, report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog=f"python -m {HISTO_MODULE}",
        allow_abbrev=False,
        description="Lecture unique de l'historique EURUSD du compte de démo A : aucun ordre, aucun montant.",
    )
    parser.add_argument("--accounts", type=Path, default=ACCOUNTS, help="comptes de démo (sans secret)")
    parser.add_argument("--compliance", type=Path, default=COMPLIANCE, help="débits du Compliance Engine")
    parser.add_argument("--server-utc-offset-seconds", help="écart du serveur, recopié du constat de D12")
    parser.add_argument("--server-offset-measured-at", help="date de cette mesure, ISO en Z, recopiée de même")
    arguments = parser.parse_args(argv)
    launched_at = _clock().now()
    try:
        offset = parse_offset(arguments.server_utc_offset_seconds, arguments.server_offset_measured_at, launched_at)
    except _RefusedError as refused:
        code, report = 1, _refusal(*refused.reasons)
    else:
        code, report = _locked(offset, launched_at, arguments.accounts, arguments.compliance)
    sys.stdout.write(json.dumps(report, ensure_ascii=True, indent=2, allow_nan=False) + "\n")
    return code


def run() -> int:
    """Point d'entrée de ``python -m`` : les journaux vont sur la sortie d'erreur, en JSON filtré."""
    configure_logging(service="histo-account-a", level="WARNING")
    return main()


if __name__ == "__main__":
    raise SystemExit(run())
