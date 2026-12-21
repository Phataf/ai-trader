"""Lecture unique D12 sur le compte de démo A : caractéristiques d'une liste fermée d'instruments et échelle des heures
rendues par le paquet Python (fiche D12 v1.4) : ``uv run --no-sync python -m traderia.mt5.d12_launch``.

Il vit dans le connecteur, parce que seul le connecteur importe MetaTrader5 ; aucune commande ``traderia`` ne l'appelle.
Le propriétaire le lance lui-même, par l'enveloppe ``ops/windows/d12-launch.ps1`` (attente de 60 s, interruption à
120 s), jamais un service ni une tâche planifiée. **Son exécution unique demande la confirmation écrite du propriétaire,
sur la fiche finale et le SHA.**

Paliers repris du lanceur D11 sans le modifier (``traderia.mt5.observation``) : poste, terminal (les cinq refus de D11),
compte. Le palier « engagements » ne lit rien : D12 n'appelle ni ``positions_get`` ni ``orders_get``. Le palier poste
ajoute l'exclusion mutuelle avec l'observation périodique et HISTO-XM (§ 7 bis), relue juste avant ``initialize``. Puis
le palier marché, pour chaque symbole de la liste : ``symbol_info`` une fois, ``symbol_info_tick`` cinq fois à 1 s
d'intervalle, ``copy_rates_from_pos`` en D1 puis en H1, trois barres chacun ; enfin ``shutdown``.

Le module officiel n'est vu qu'à travers une liste blanche (``MT5_FUNCTIONS``) : toute autre fonction lève sans jamais
atteindre le module. Le rapport, un JSON sur la sortie standard, est construit par liste blanche : aucun prix, aucun
spread, aucun montant, aucun numéro de compte ni serveur ; seulement les caractéristiques nommées, les heures brutes
(entiers, jamais convertis) et les heures UTC du poste à fuseau explicite. Code de sortie 0 si la lecture est faite,
1 à chaque refus. Un refus avant ``initialize`` porte ``mt5_called: false`` : rien n'a été tenté.

Verrou des lectures MT5 (``traderia.mt5.read_lock``) : pris juste après l'analyse des arguments, avant la configuration,
le paquet et la table des processus ; rendu en dernier, après ``shutdown``, dans tous les cas. Refusé : code 1, résultat
« refus », palier ``null``, motif ``READ_LOCK_HELD`` ou ``READ_LOCK_UNAVAILABLE``, rien n'est lu.
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import operator
import os
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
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
from .host import HostUnreadableError, LocalMachine
from .observation import OBSERVED_ACCOUNT, Machine, Observation, ObservationStoppedError
from .official import OfficialModuleUnavailableError, is_official_module, load_official_module
from .process_lines import ProcessLine, process_lines
from .rate_limit import RateLimiter
from .read_lock import ReadLockRefusedError, held

__all__ = ["main"]

_log = structlog.get_logger(__name__)

ACCOUNTS: Final = Path("config/demo/accounts.yaml")
COMPLIANCE: Final = Path("config/compliance.yaml")

# --- exclusion mutuelle avec l'observation périodique (fiche, § 7 bis) : trois constantes partagées -----------------
D12_MODULE: Final = "traderia.mt5.d12_launch"
D12_WRAPPER_SCRIPT: Final = "d12-launch.ps1"
OBSERVATION_LOOP_SCRIPT: Final = "observation-loop.ps1"
OBSERVATION_LAUNCH_SCRIPT: Final = "observation-launch"  # lanceur D11, seul ou enfant de la boucle
OBSERVATION_LAUNCH_MODULE: Final = "traderia.mt5.observation_launch"
HISTO_MODULE: Final = "traderia.mt5.histo_launch"  # lecture HISTO-XM : mêmes noms que la boucle (test)
HISTO_WRAPPER_SCRIPT: Final = "histo-launch.ps1"
# Une seule liste de vérité, tenue d'accord avec la boucle, le lanceur d'observation et l'enveloppe de D12 (test).
POWERSHELL_IMAGES: Final = frozenset({"powershell.exe", "pwsh.exe", "powershell_ise.exe"})

# --- liste fermée et liste blanche (fiche, § 3, § 4 et § 8 ; choix du propriétaire du 2026-12-20) -----------------
SYMBOLS: Final = ("EURUSD",)
GOLD_NAMES: Final = ("GOLD", "XAU")
SYMBOL_FIELDS: Final = (
    "digits",
    "point",
    "trade_contract_size",
    "trade_tick_size",
    "volume_min",
    "volume_max",
    "volume_step",
    "trade_stops_level",
    "trade_freeze_level",
    "trade_mode",
    "trade_exemode",
    "filling_mode",
    "order_mode",
    "trade_calc_mode",
    "currency_base",
    "currency_profit",
    "currency_margin",
    "swap_mode",
    "swap_long",
    "swap_short",
    "swap_rollover3days",
)
MT5_FUNCTIONS: Final = (
    "initialize",
    "last_error",
    "terminal_info",
    "account_info",
    "symbol_info",
    "symbol_info_tick",
    "copy_rates_from_pos",
    "shutdown",
)
"""Seules fonctions du paquet que D12 appelle (fiche, § 7). ``order_send``, ``order_check``, ``symbol_select``,
``symbols_get``, ``positions_get``, ``orders_get`` et les historiques n'y sont pas."""

TICK_READS: Final = 5
TICK_INTERVAL_SECONDS: Final = 1.0
BAR_COUNT: Final = 3
BAR_TIMEFRAMES: Final = ("D1", "H1")
LIVE_TICK_MAX_GAP: Final = timedelta(seconds=5)  # H-CLK-02 : un tick vivant change entre deux lectures proches
MINUTE_MS: Final = 60 * 1000
QUARTER_HOUR_MS: Final = 15 * MINUTE_MS
RESIDUAL_TOLERANCE_MS: Final = 60 * 1000  # R4 : au-delà, « mesuré, résidu anormal »
SECONDS_PER_DAY: Final = 86_400

MEASURED: Final = "mesuré"
MEASURED_ABNORMAL: Final = "mesuré, résidu anormal"
NOT_MEASURED_OLD_TICK: Final = "non mesuré, tick ancien"
NOT_MEASURED_HISTORY: Final = "non mesuré, historique incomplet"

SCOPE: Final = (
    "faits du compte de démo A, lecture unique : ne qualifie ni AC1-15, ni AC1-20, ni AC1-22, ni AC1-30 ; ne vaut ni "
    "pour R, ni pour un autre compte, ni comme mesure générale de XM"
)
"""Ce que le rapport apporte, et ce qu'il n'apporte pas (relecture du chantier 6, D12-2 et D12-3)."""

NOTES: Final = (
    "état du terminal et du compte vérifié à l'ouverture seulement : ils ne sont pas relus pendant les lectures de "
    "marché",
    "lire result avant data_origin : un refus survenu après le chargement du paquet porte une provenance sans "
    "aucune donnée lue",
    "écart d'horloge toujours présenté avec sa fenêtre (window_ms) : l'heure UTC retenue est celle d'après l'appel",
)
"""Trois phrases fixes, de même nature que ``SCOPE``, dans tout rapport (relecture du code par le chantier 6, R2, R4
et R6) : rien ne vient de MT5, rien n'est calculé."""

type Report = dict[str, object]
_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_MILLISECOND: Final = timedelta(milliseconds=1)


class ForbiddenCallError(RuntimeError):
    """Une fonction hors de la liste blanche a été demandée : jamais transmise au module."""


class _RefusedError(Exception):
    def __init__(self, *reasons: str) -> None:
        super().__init__(*reasons)
        self.reasons = reasons


class Gate:
    """Le module derrière la liste blanche ``MT5_FUNCTIONS`` : une fonction de la liste est transmise et notée ; toute
    autre rend une fonction qui lève ``ForbiddenCallError`` sans jamais demander quoi que ce soit au module."""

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


def exclusion_reasons(lines: Sequence[ProcessLine], own_pid: int) -> tuple[str, ...]:
    """Motifs qui interdisent D12 (fiche, § 7 bis), triés ; aucun : la voie est libre.

    - ``OBSERVATION_RUNNING`` : un PowerShell nomme le script de la boucle ou le lanceur d'observation ;
    - ``OBSERVATION_LAUNCHER_RUNNING`` : un processus nomme le module du lanceur D11 ;
    - ``HISTO_RUNNING`` : un processus nomme le module de HISTO-XM, ou un PowerShell nomme son enveloppe ;
    - ``POWERSHELL_UNREADABLE`` : la ligne d'un PowerShell (``powershell.exe``, ``pwsh.exe`` ou
      ``powershell_ise.exe``) ne se lit pas (prudence, comme D4-bis).

    Son propre processus n'est jamais compté. Le nom du script se compare sans tenir compte de la casse, comme Windows.
    """
    reasons: set[str] = set()
    for found in lines:
        if found.pid == own_pid:
            continue
        powershell = PureWindowsPath(found.image).name.lower() in POWERSHELL_IMAGES
        line = found.command_line
        if line is None:
            if powershell:
                reasons.add("POWERSHELL_UNREADABLE")
            continue
        lowered = line.lower()
        if powershell and (OBSERVATION_LOOP_SCRIPT in lowered or OBSERVATION_LAUNCH_SCRIPT in lowered):
            reasons.add("OBSERVATION_RUNNING")
        if OBSERVATION_LAUNCH_MODULE in lowered:
            reasons.add("OBSERVATION_LAUNCHER_RUNNING")
        if HISTO_MODULE in lowered or (powershell and HISTO_WRAPPER_SCRIPT in lowered):
            reasons.add("HISTO_RUNNING")
    return tuple(sorted(reasons))


class D12Observation(Observation):
    """Le rattachement de D11, sans le palier « engagements », avec l'exclusion mutuelle au palier poste."""

    def __init__(
        self,
        gate: Gate,
        config: DemoAccountConfig,
        limiter: RateLimiter,
        *,
        machine: Machine,
        clock: Clock,
        processes: Callable[[], Sequence[ProcessLine]],
        own_pid: int,
        official: bool,
    ) -> None:
        super().__init__(gate, config, limiter, machine=machine, clock=clock, history_baseline=False)
        self._official = official  # la porte cache le module : la provenance se lit sur le module lui-même
        self._processes = processes
        self._own_pid = own_pid

    def _check_machine(self) -> None:
        """Poste de D11, puis la table des processus : appelée juste avant ``initialize``, et de nouveau après."""
        super()._check_machine()
        try:
            lines = self._processes()
        except HostUnreadableError:
            lines = None
        if lines is None:
            raise ObservationStoppedError("PROCESSES_UNREADABLE")
        reasons = exclusion_reasons(lines, self._own_pid)
        if reasons:
            raise ObservationStoppedError(*reasons)

    def _commitments_tier(self) -> None:
        """D12 ne lit ni positions ni ordres (fiche, § 7) : ce palier ne fait aucun appel."""


@dataclass(frozen=True, slots=True)
class _TickRead:
    time_msc: int | None
    before: datetime
    after: datetime


@dataclass(frozen=True, slots=True)
class _Bars:
    count: int
    open_times: tuple[int | None, ...]
    last_error_code: int | None

    @property
    def complete(self) -> bool:
        return self.count >= BAR_COUNT and None not in self.open_times


class Market:
    """Le palier marché : les lectures de la fiche (§ 4), dans l'ordre, chacune derrière le limiteur."""

    def __init__(self, gate: Gate, limiter: RateLimiter, clock: Clock, sleep: Callable[[float], None]) -> None:
        self._gate = gate
        self._limiter = limiter
        self._clock = clock
        self._sleep = sleep

    def _read(self, category: RequestCategory, name: str, *args: object) -> Any:
        symbol = args[0] if category is RequestCategory.PRICE_POLL else None
        self._limiter.acquire(category, symbol if isinstance(symbol, str) else None)
        return getattr(self._gate, name)(*args)

    def symbol(self, name: str) -> Report:
        info = self._read(RequestCategory.INFO, "symbol_info", name)
        if info is None:
            return {"name": name, "known": False}
        ticks = []
        for rank in range(TICK_READS):
            if rank:
                self._sleep(TICK_INTERVAL_SECONDS)
            before = self._clock.now()
            tick = self._read(RequestCategory.PRICE_POLL, "symbol_info_tick", name)
            after = self._clock.now()
            ticks.append(_TickRead(None if tick is None else _raw_int(getattr(tick, "time_msc", None)), before, after))
        bars = {timeframe: self._bars(name, timeframe) for timeframe in BAR_TIMEFRAMES}
        return {
            "name": name,
            "known": True,
            "characteristics": {field: _plain(getattr(info, field, None)) for field in SYMBOL_FIELDS},
            "ticks": _ticks_report(ticks),
            "bars_d1": _bars_report(bars["D1"]),
            "bars_h1": _bars_report(bars["H1"]),
            "clock_offset": _clock_offset(ticks),
            "d1_alignment": _d1_alignment(bars["D1"]),
        }

    def _bars(self, name: str, timeframe: str) -> _Bars:
        rows = self._read(
            RequestCategory.HISTORY, "copy_rates_from_pos", name, TIMEFRAME_CODES[timeframe], 0, BAR_COUNT
        )
        found = () if rows is None else tuple(_raw_int(_bar_time(row)) for row in rows)
        bars = _Bars(len(found), found, None)
        if not bars.complete:  # R2 : last_error une fois, tout de suite ; aucun second appel de barres
            bars = _Bars(bars.count, bars.open_times, _error_code(self._gate))
        return bars


def _bar_time(row: Any) -> object:
    try:
        return row["time"]
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def _error_code(gate: Gate) -> int | None:
    """Code entier de ``last_error``, jamais son message ; ``None`` s'il n'a pas la forme du paquet."""
    try:
        error = gate.last_error()
    except Exception as exc:
        _log.error("d12.last_error_failed", error=type(exc).__name__)
        return None
    if isinstance(error, tuple) and len(error) == 2:
        return _raw_int(error[0])
    return None


def _raw_int(value: object) -> int | None:
    """Entier brut (entier Python ou entier de NumPy), jamais un booléen ni un nombre décimal ; sinon ``None``."""
    if isinstance(value, bool):
        return None
    try:
        return operator.index(value)  # type: ignore[arg-type]
    except TypeError:
        return None


def _plain(value: object) -> bool | int | float | str | None:
    """Valeur d'une caractéristique telle que JSON la porte ; un nombre non fini ou un autre type : ``None``."""
    if isinstance(value, bool | str):
        return value
    number = _raw_int(value)
    if number is not None:
        return number
    if isinstance(value, SupportsFloat):
        try:
            converted = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return converted if math.isfinite(converted) else None
    return None


def _ms(instant: datetime) -> int:
    return (instant - _EPOCH) // _MILLISECOND


def _iso(instant: datetime) -> str:
    return instant.astimezone(UTC).isoformat()


def _live(ticks: Sequence[_TickRead]) -> list[bool]:
    """Un tick est vivant si son heure a changé depuis la lecture précédente, faite moins de 5 s avant (H-CLK-02)."""
    live = [False]
    for previous, current in itertools.pairwise(ticks):
        live.append(
            current.time_msc is not None
            and previous.time_msc is not None
            and current.time_msc != previous.time_msc
            and current.before - previous.before < LIVE_TICK_MAX_GAP
        )
    return live


def _ticks_report(ticks: Sequence[_TickRead]) -> list[Report]:
    return [
        {"time_msc": tick.time_msc, "utc_before": _iso(tick.before), "utc_after": _iso(tick.after), "live": live}
        for tick, live in zip(ticks, _live(ticks), strict=True)
    ]


def _round_half_away(value: int, unit: int) -> int:
    """Nombre entier de ``unit`` le plus proche de ``value``, l'égalité tranchée loin de zéro ; le signe est gardé."""
    quotient = (abs(value) + unit // 2) // unit
    return quotient if value >= 0 else -quotient


def _clock_offset(ticks: Sequence[_TickRead]) -> Report:
    """Écart brut entre l'échelle de MT5 et l'UTC du poste, sur le premier tick vivant (§ 5 et R4).

    ``offset_ms`` = heure brute du tick moins l'heure UTC du poste juste après la lecture ; le tick a été coté entre la
    lecture précédente et celle-ci, d'où la fenêtre ``window_ms``. Le résidu se compte par rapport au multiple de
    15 minutes le plus proche ; au-delà de 60 s, « mesuré, résidu anormal ». Rien n'est arrondi en silence."""
    for rank, live in enumerate(_live(ticks)):
        tick, previous = ticks[rank], ticks[rank - 1]
        if not live or tick.time_msc is None:
            continue
        offset = tick.time_msc - _ms(tick.after)
        residual = offset - _round_half_away(offset, QUARTER_HOUR_MS) * QUARTER_HOUR_MS
        return {
            "state": MEASURED if abs(residual) <= RESIDUAL_TOLERANCE_MS else MEASURED_ABNORMAL,
            "offset_ms": offset,
            "nearest_minute": _round_half_away(offset, MINUTE_MS),
            "residual_ms": residual,
            "window_ms": _ms(tick.after) - _ms(previous.before),
        }
    return {"state": NOT_MEASURED_OLD_TICK}


def _bars_report(bars: _Bars) -> Report:
    return {"count": bars.count, "open_times": list(bars.open_times), "last_error_code": bars.last_error_code}


def _d1_alignment(bars: _Bars) -> Report:
    """Heure du jour, dans l'échelle brute, de l'ouverture des barres D1 : 0 si l'échelle suit le jour du serveur."""
    if not bars.complete:
        return {"state": NOT_MEASURED_HISTORY}
    return {
        "state": MEASURED,
        "open_seconds_of_day": [time_ % SECONDS_PER_DAY for time_ in bars.open_times if time_ is not None],
    }


# --- lanceur ---------------------------------------------------------------------------------------------------------


def local_machine() -> LocalMachine:
    return LocalMachine()


def local_processes() -> tuple[ProcessLine, ...]:
    return process_lines()


def own_pid() -> int:
    return os.getpid()


def build_limiter(policy: RateLimitPolicy) -> RateLimiter:
    """Débits du Compliance Engine, sans journal de budget : D12 n'écrit rien."""
    return RateLimiter(policy, monotonic=time.monotonic, sleep=time.sleep)


def _clock() -> Clock:
    return SystemClock()


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _configuration(accounts: Path, compliance: Path) -> tuple[DemoAccountConfig, RateLimitPolicy]:
    """Le fichier des comptes ne porte que ``xm-demo-a`` (fiche, § 4, palier 1)."""
    try:
        known = load_demo_accounts(accounts)
        if set(known) != {OBSERVED_ACCOUNT}:
            raise _RefusedError("ACCOUNTS_NOT_ONLY_A")
        config = known[OBSERVED_ACCOUNT].require_filled()
        policy = RateLimitPolicy.model_validate(read_yaml(compliance)["compliance"])
    except (ConfigError, ValidationError, KeyError, TypeError):
        raise _RefusedError("CONFIGURATION_REFUSED") from None
    return config, policy


def _package_version(module: object) -> str | None:
    version = getattr(module, "__version__", None)
    return version if isinstance(version, str) else None


def _base() -> Report:
    return {"data_origin": None, "account": "compte de démo A", "scope": SCOPE, "notes": list(NOTES)}


def _read(accounts: Path, compliance: Path) -> tuple[int, Report]:
    base = _base()
    gate: Gate | None = None
    observation: D12Observation | None = None
    try:
        config, policy = _configuration(accounts, compliance)
        try:
            module = load_official_module()
        except OfficialModuleUnavailableError:
            raise _RefusedError("OFFICIAL_PACKAGE_UNAVAILABLE") from None
        official = is_official_module(module)
        base["data_origin"] = (DataOrigin.XM_DEMO if official else DataOrigin.SIMULATED).value
        gate = Gate(module)
        limiter = build_limiter(policy)
        clock = _clock()
        observation = D12Observation(
            gate,
            config,
            limiter,
            machine=local_machine(),
            clock=clock,
            processes=local_processes,
            own_pid=own_pid(),
            official=official,
        )
        try:
            facts = observation.open()
            market = Market(gate, limiter, clock, _sleep)
            symbols = [_read_symbol(market, name) for name in SYMBOLS]
        finally:
            observation.close()
    except (_RefusedError, ObservationStoppedError) as stopped:
        report: Report = base | {"result": "refus", "palier": None, "reasons": list(stopped.reasons)}
        if isinstance(stopped, ObservationStoppedError):
            report["palier"] = stopped.tier
            if stopped.initialize_failed:  # entier brut ou null, jamais interprété ici
                report["attach_error_code"] = stopped.attach_error_code
        return 1, report | _progress(gate, observation)
    return 0, base | {
        "result": "lu",
        "package_version": _package_version(module),
        "terminal_build": _raw_int(facts.build),
        "symbols": symbols,
    } | _progress(gate, observation)


def _read_symbol(market: Market, name: str) -> Report:
    """Un symbole ; toute erreur imprévue arrête la lecture au palier marché, sans jamais citer l'erreur d'origine."""
    try:
        return market.symbol(name)
    except ForbiddenCallError:
        stopped = ObservationStoppedError("FORBIDDEN_CALL", tier="marché")
    except Exception as exc:
        _log.error("d12.market_failed", error=type(exc).__name__)
        stopped = ObservationStoppedError("UNEXPECTED_FAILURE", tier="marché")
    raise stopped  # hors du ``except`` : l'erreur d'origine ne suit pas


def _progress(gate: Gate | None, observation: D12Observation | None) -> Report:
    progress = None if observation is None else observation.progress
    return {
        "mt5_called": gate is not None and "initialize" in gate.called,
        "attached": progress is not None and progress.attached,
        "account_checked": progress is not None and progress.account_checked,
    }


def _locked(accounts: Path, compliance: Path) -> tuple[int, Report]:
    """La lecture sous le verrou des lectures ; un refus du verrou ne lit rien."""
    try:
        with held():
            code, report = _read(accounts, compliance)
    except ReadLockRefusedError as refused:
        return 1, _base() | {"result": "refus", "palier": None, "reasons": [refused.reason]} | _progress(None, None)
    return code, report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m traderia.mt5.d12_launch",
        description="Lecture unique D12 sur le compte de démo A : caractéristiques et heures, aucun ordre, aucun prix.",
    )
    parser.add_argument("--accounts", type=Path, default=ACCOUNTS, help="comptes de démo (sans secret)")
    parser.add_argument("--compliance", type=Path, default=COMPLIANCE, help="débits du Compliance Engine")
    arguments = parser.parse_args(argv)
    code, report = _locked(arguments.accounts, arguments.compliance)
    sys.stdout.write(json.dumps(report, ensure_ascii=True, indent=2, allow_nan=False) + "\n")
    return code


def run() -> int:
    """Point d'entrée de ``python -m`` : les journaux vont sur la sortie d'erreur, en JSON filtré."""
    configure_logging(service="d12-account-a", level="WARNING")
    return main()


if __name__ == "__main__":
    raise SystemExit(run())
