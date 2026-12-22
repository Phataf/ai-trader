"""Contrôle qualité des barres : intégrité, doublons, horodatages, trous, interruptions de marché, prix, spreads et
volumes, convention horaire, couverture. Il constate et compte ; il ne corrige rien (l'import retire seulement les
doublons et les lignes refusées, et le rapport le dit).

Les seuils sont des paramètres (``QualityThresholds``), enregistrés dans le rapport pour rejouer le contrôle.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Final

import numpy as np
import numpy.typing as npt
from pydantic import JsonValue

from traderia.core.contracts import Bar, DataOrigin
from traderia.core.contracts.lab import DataQualityReport, QualityFinding, QualitySeverity
from traderia.core.contracts.market import Timeframe
from traderia.lab.registry.server_day import UTC_MIDNIGHT, ServerDay
from traderia.storage.market import TIMEFRAMES

from .mt5_csv import RowIssue
from .server_days import is_known

CHECKER_VERSION: Final = "1.1.0"
"""Version des règles et des seuils par défaut, écrite dans chaque rapport. 1.1.0 : fermetures hebdomadaires."""
UNKNOWN_CLOSURE: Final = "fermeture hebdomadaire habituelle non établie"
"""Début du constat qui dit qu'une panne collée à un week-end ne se verrait pas (``open_defects`` le reconnaît)."""
SATURDAY: Final = 5
SUNDAY: Final = 6


@dataclass(frozen=True, slots=True)
class QualityThresholds:
    """Changer un défaut demande une nouvelle ``CHECKER_VERSION`` : les jeux enregistrés sont alors à contrôler de
    nouveau (``recheck_dataset``). **Changer ``max_invalid_rate`` ou ``coverage_tolerance_days`` coûte plus** : leurs
    constats ne se recalculent pas sur les barres enregistrées, donc ``recheck_dataset`` refuse et tous les jeux
    existants sont à importer de nouveau, depuis leur source."""

    max_invalid_rate: float = 0.001  # au-delà : erreur
    max_intraday_gap_minutes: int = 120  # trou hors fin de semaine : avertissement au-delà
    stale_run_bars: int = 30  # suite de barres figées (OHLC identiques au close précédent)
    outlier_robust_z: float = 15.0  # écart robuste (médiane, MAD) d'un rendement ou d'une amplitude
    spread_max_median_multiple: float = 10.0
    volume_max_median_multiple: float = 50.0
    expect_weekend_closure: bool = True  # devises, métaux, indices ; un rapport à faux ne sert aucune expérience
    weekly_open_hours_utc: tuple[int, int] = (20, 23)  # ouverture du dimanche attendue (17 h à New York)
    min_weekly_open_share: float = 0.8
    coverage_tolerance_days: int = 7
    weekly_closure_tolerance_minutes: int = 60  # changement d'heure du serveur ou de la place de cotation
    min_weekly_closures: int = 4  # en dessous, aucune fermeture habituelle n'est établie
    min_usual_closure_share: float = 0.5  # la fermeture habituelle est celle de plus de cette part des semaines

    def as_dict(self) -> dict[str, JsonValue]:
        data: dict[str, JsonValue] = asdict(self)
        data["weekly_open_hours_utc"] = list(self.weekly_open_hours_utc)
        return data


DEFAULT_THRESHOLDS: Final = QualityThresholds()


def changed_thresholds(recorded: Mapping[str, JsonValue]) -> list[str]:
    """Seuils d'un rapport qui diffèrent des seuils par défaut, manquants et inconnus compris."""
    current = DEFAULT_THRESHOLDS.as_dict()
    names = sorted(current.keys() | recorded.keys())
    return [n for n in names if n not in recorded or n not in current or recorded[n] != current[n]]


def open_defects(report: DataQualityReport) -> tuple[QualityFinding, ...]:
    """Constats que rien n'explique encore : tout avertissement ou erreur, et une fermeture hebdomadaire non établie,
    même en simple information, car une panne collée au week-end ne se verrait alors pas. Un jour férié en fait partie :
    seul un calendrier de séances de l'instrument, qui n'existe pas encore, pourra l'expliquer."""
    return tuple(f for f in report.findings if f.severity != "INFO" or UNKNOWN_CLOSURE in f.detail)


def _utc(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, tz=UTC)


def _finding(
    check: str,
    severity: QualitySeverity,
    count: int,
    detail: str,
    *,
    symbol: str | None,
    times: npt.NDArray[np.int64] | None = None,
) -> QualityFinding:
    first = last = None
    if times is not None and times.size:
        first, last = _utc(int(times.min())), _utc(int(times.max()))
    return QualityFinding.model_validate(
        {
            "check": check,
            "severity": severity,
            "symbol": symbol,
            "count": count,
            "first_at": first,
            "last_at": last,
            "detail": detail[:500],
        }
    )


@dataclass(frozen=True, slots=True)
class _Columns:
    t: npt.NDArray[np.int64]
    o: npt.NDArray[np.float64]
    h: npt.NDArray[np.float64]
    low: npt.NDArray[np.float64]
    c: npt.NDArray[np.float64]
    volume: npt.NDArray[np.int64]
    spread: npt.NDArray[np.int64]

    @classmethod
    def of(cls, bars: Sequence[Bar]) -> _Columns:
        return cls(
            np.array([int(b.open_time_utc.timestamp()) for b in bars], dtype=np.int64),
            np.array([float(b.open) for b in bars], dtype=np.float64),
            np.array([float(b.high) for b in bars], dtype=np.float64),
            np.array([float(b.low) for b in bars], dtype=np.float64),
            np.array([float(b.close) for b in bars], dtype=np.float64),
            np.array([b.tick_volume for b in bars], dtype=np.int64),
            np.array([b.spread_points for b in bars], dtype=np.int64),
        )

    def sorted_unique(self) -> _Columns:
        _, index = np.unique(self.t, return_index=True)  # première occurrence de chaque instant, triée
        return _Columns(
            self.t[index],
            self.o[index],
            self.h[index],
            self.low[index],
            self.c[index],
            self.volume[index],
            self.spread[index],
        )


def _robust_outliers(values: npt.NDArray[np.float64], limit: float) -> npt.NDArray[np.bool_]:
    if values.size < 20:
        return np.zeros(values.size, dtype=bool)
    median = float(np.median(values))
    deviation = np.abs(values - median)
    # Échelle robuste : écart absolu médian, ou écart absolu moyen quand des prix discrets rendent le premier presque
    # nul (barres M1 au tick près) ; les deux estiment l'écart type d'une loi normale.
    scale = max(float(np.median(deviation)) * 1.4826, float(deviation.mean()) * 1.2533)
    if scale == 0:
        return np.zeros(values.size, dtype=bool)
    return np.asarray(deviation / scale > limit)


def _spans_saturday(start: npt.NDArray[np.int64], end: npt.NDArray[np.int64]) -> npt.NDArray[np.bool_]:
    """Vrai si l'intervalle ]start, end[ contient un instant du samedi (UTC) : fermeture de fin de semaine."""
    days_start = start // 86400
    days_end = end // 86400
    result = np.zeros(start.size, dtype=bool)
    for offset in range(8):  # au plus une semaine d'écart à examiner
        day = days_start + offset
        weekday = (day + 3) % 7  # 1970-01-01 était un jeudi (lundi = 0)
        result |= (weekday == SATURDAY) & (day <= days_end)
    return result


def check_bars(
    bars: Sequence[Bar],
    *,
    symbol: str,
    timeframe: Timeframe,
    issues: Sequence[RowIssue] = (),
    rows_read: int | None = None,
    has_spread: bool = True,
    has_volume: bool = True,
    expected_period: tuple[datetime, datetime] | None = None,
    thresholds: QualityThresholds = DEFAULT_THRESHOLDS,
    server_day: ServerDay = UTC_MIDNIGHT,
) -> list[QualityFinding]:
    """Constats sur les barres d'un symbole et d'une unité de temps, dans l'ordre du fichier. ``server_day``, pour la
    ``D1`` et des barres ``SIMULATED`` seulement, est la journée sur laquelle l'ouverture se juge ; une autre que le
    défaut est écrite dans un constat d'information."""
    if not is_known(server_day):
        raise ValueError(f"journée hors de la liste du contrôle qualité : {server_day.server_day_id}")
    if not server_day.is_default and timeframe != "D1":
        raise ValueError(f"une journée du serveur ne se déclare que pour la D1, pas pour {timeframe}")
    if not server_day.is_default and any(bar.data_origin is not DataOrigin.SIMULATED for bar in bars):
        raise ValueError("une journée déclarée est une hypothèse : barres SIMULATED seulement")
    findings: list[QualityFinding] = []
    total = rows_read if rows_read is not None else len(bars) + len(issues)
    if issues:
        rate = len(issues) / max(total, 1)
        severity: QualitySeverity = "ERROR" if rate > thresholds.max_invalid_rate else "WARNING"
        sample = "; ".join(f"ligne {i.line} : {i.reason}" for i in issues[:3])
        findings.append(
            _finding("INVALID_ROW", severity, len(issues), f"{rate:.4%} des lignes ; {sample}", symbol=symbol)
        )
    if not bars:
        findings.append(_finding("COVERAGE", "ERROR", 1, "aucune barre valide", symbol=symbol))
        return findings
    if any(bar.symbol != symbol or bar.timeframe != timeframe for bar in bars):
        raise ValueError("barres d'un autre symbole ou d'une autre unité de temps")
    raw = _Columns.of(bars)
    step = int(TIMEFRAMES[timeframe].total_seconds())
    findings += _order_and_duplicates(raw, bars, symbol)
    if server_day.is_default:
        misaligned = raw.t % step != 0
    else:
        misaligned = np.array([server_day.start_of(b.open_time_utc) != b.open_time_utc for b in bars], dtype=bool)
        findings.append(
            _finding(
                "MISALIGNED",
                "INFO",
                len(bars),
                f"ouvertures jugées sur la journée {server_day.label}",
                symbol=symbol,
                times=raw.t,
            )
        )
    if misaligned.any():
        findings.append(
            _finding(
                "MISALIGNED",
                "ERROR",
                int(misaligned.sum()),
                f"ouverture non alignée sur {timeframe}",
                symbol=symbol,
                times=raw.t[misaligned],
            )
        )
    cols = raw.sorted_unique()
    findings += _gaps_and_sessions(cols, step, symbol, thresholds)
    findings += _prices(cols, symbol, thresholds)
    findings += _spreads_and_volumes(cols, symbol, thresholds, has_spread=has_spread, has_volume=has_volume)
    if expected_period is not None:
        findings += _coverage(cols, step, expected_period, symbol, thresholds)
    return findings


def _order_and_duplicates(raw: _Columns, bars: Sequence[Bar], symbol: str) -> list[QualityFinding]:
    findings = []
    backwards = np.flatnonzero(np.diff(raw.t) < 0)
    if backwards.size:
        findings.append(
            _finding(
                "NON_MONOTONIC",
                "WARNING",
                int(backwards.size),
                "horodatages qui reculent dans le fichier",
                symbol=symbol,
                times=raw.t[backwards + 1],
            )
        )
    seen: dict[int, Bar] = {}
    exact: list[int] = []
    conflicting: list[int] = []
    for moment, bar in zip(raw.t.tolist(), bars, strict=True):
        first = seen.setdefault(moment, bar)
        if first is not bar:
            (exact if first == bar else conflicting).append(moment)
    if exact:
        findings.append(
            _finding(
                "DUPLICATE",
                "WARNING",
                len(exact),
                "doublons identiques, retirés à l'import",
                symbol=symbol,
                times=np.array(exact, dtype=np.int64),
            )
        )
    if conflicting:
        findings.append(
            _finding(
                "DUPLICATE",
                "ERROR",
                len(conflicting),
                "même instant, valeurs différentes : première occurrence conservée à l'import",
                symbol=symbol,
                times=np.array(conflicting, dtype=np.int64),
            )
        )
    return findings


def _gaps_and_sessions(cols: _Columns, step: int, symbol: str, th: QualityThresholds) -> list[QualityFinding]:
    findings = []
    weekday = (cols.t // 86400 + 3) % 7
    if th.expect_weekend_closure:
        saturday = weekday == SATURDAY
        if saturday.any():
            findings.append(
                _finding(
                    "OUT_OF_SESSION",
                    "WARNING",
                    int(saturday.sum()),
                    "barres un samedi (UTC), marché censé fermé",
                    symbol=symbol,
                    times=cols.t[saturday],
                )
            )
    if cols.t.size < 2:
        return findings
    delta = np.diff(cols.t)
    start, end = cols.t[:-1], cols.t[1:]
    gap = delta > step
    weekend = _spans_saturday(start, end) if th.expect_weekend_closure else np.zeros(delta.size, dtype=bool)
    intraday = gap & ~weekend
    missing = int(((delta[intraday] // step) - 1).sum()) if intraday.any() else 0
    if missing:
        findings.append(
            _finding(
                "GAP",
                "INFO",
                missing,
                f"{missing} barres manquantes hors fin de semaine ({int(intraday.sum())} interruptions)",
                symbol=symbol,
                times=start[intraday],
            )
        )
    long_gap = intraday & (delta > th.max_intraday_gap_minutes * 60)
    if long_gap.any():
        longest = int(delta[long_gap].max()) // 60
        findings.append(
            _finding(
                "GAP",
                "WARNING",
                int(long_gap.sum()),
                f"interruptions de plus de {th.max_intraday_gap_minutes} min hors fin de semaine "
                f"(la plus longue : {longest} min)",
                symbol=symbol,
                times=start[long_gap],
            )
        )
    findings += _weekly_closures(start[weekend & gap] + step, end[weekend & gap], step, symbol, th)
    if th.expect_weekend_closure and weekend.any():
        opens = end[weekend & gap]
        hours = (opens % 86400) // 3600
        open_day = (opens // 86400 + 3) % 7
        low, high = th.weekly_open_hours_utc
        expected = (open_day == SUNDAY) & (hours >= low) & (hours <= high)
        share = float(expected.mean()) if opens.size else 1.0
        if opens.size and share < th.min_weekly_open_share:
            findings.append(
                _finding(
                    "TIMEZONE",
                    "WARNING",
                    int((~expected).sum()),
                    f"{share:.0%} des ouvertures hebdomadaires le dimanche entre {low} h et {high} h UTC : "
                    "convention horaire douteuse",
                    symbol=symbol,
                    times=opens[~expected],
                )
            )
    return findings


def _hours(seconds: int) -> str:
    hours, minutes = divmod(seconds // 60, 60)
    return f"{hours} h {minutes:02d}" if minutes else f"{hours} h"


def _weekly_closures(
    closed: npt.NDArray[np.int64], opened: npt.NDArray[np.int64], step: int, symbol: str, th: QualityThresholds
) -> list[QualityFinding]:
    """Fermetures hebdomadaires (clôture de la dernière barre, ouverture de la suivante) qui s'écartent de la fermeture
    habituelle **du jeu lui-même** : une panne collée au week-end l'allonge. Un jour férié aussi : le constat donne les
    dates, il n'explique rien. Sans fermeture habituelle établie, le rapport le dit."""
    if not closed.size:
        return []
    lengths = opened - closed
    tolerance = th.weekly_closure_tolerance_minutes * 60
    near = {int(v): int((np.abs(lengths - v) <= tolerance).sum()) for v in np.unique(lengths)}
    usual = max(near, key=lambda v: (near[v], int((lengths == v).sum()), -v))
    few = closed.size < th.min_weekly_closures
    if few or near[usual] <= closed.size * th.min_usual_closure_share:
        reason = (
            f"moins de {th.min_weekly_closures} fermetures"
            if few
            else f"au plus {near[usual]} fermetures sur {closed.size} de même durée"
        )
        return [
            _finding(
                "GAP",
                "INFO" if few else "WARNING",
                int(closed.size),
                f"{UNKNOWN_CLOSURE} ({reason}) : une panne collée à un week-end ne se voit "
                f"pas ; durées de {_hours(int(lengths.min()))} à {_hours(int(lengths.max()))}",
                symbol=symbol,
                times=np.concatenate([closed, opened]),
            )
        ]
    findings = []
    for index in np.flatnonzero(np.abs(lengths - usual) > tolerance):
        length = int(lengths[index])
        findings.append(
            _finding(
                "GAP",
                "WARNING",
                max(1, abs(length - usual) // step),
                f"fermeture hebdomadaire de {_hours(length)}, plus {'longue' if length > usual else 'courte'} que "
                f"l'habituelle ({_hours(usual)}) : panne, jour férié ou horaire changé",
                symbol=symbol,
                times=np.array([closed[index], opened[index]], dtype=np.int64),
            )
        )
    return findings


def _prices(cols: _Columns, symbol: str, th: QualityThresholds) -> list[QualityFinding]:
    findings = []
    if cols.t.size >= 2:
        returns = np.log(cols.c[1:] / cols.c[:-1])
        jumps = _robust_outliers(returns, th.outlier_robust_z)
        if jumps.any():
            findings.append(
                _finding(
                    "OUTLIER",
                    "WARNING",
                    int(jumps.sum()),
                    f"variations de clôture au-delà de {th.outlier_robust_z} écarts robustes "
                    f"(max {float(np.abs(returns).max()):.4%})",
                    symbol=symbol,
                    times=cols.t[1:][jumps],
                )
            )
    ranges = np.log(cols.h / cols.low)
    wide = _robust_outliers(ranges, th.outlier_robust_z) & (ranges > 0)
    if wide.any():
        findings.append(
            _finding(
                "OUTLIER",
                "WARNING",
                int(wide.sum()),
                "amplitudes de barre aberrantes",
                symbol=symbol,
                times=cols.t[wide],
            )
        )
    flat = (cols.o == cols.h) & (cols.h == cols.low) & (cols.low == cols.c)
    flat[1:] &= cols.o[1:] == cols.c[:-1]
    runs = _runs(flat, th.stale_run_bars)
    if runs:
        findings.append(
            _finding(
                "STALE",
                "WARNING",
                len(runs),
                f"suites d'au moins {th.stale_run_bars} barres figées",
                symbol=symbol,
                times=cols.t[[start for start, _ in runs]],
            )
        )
    return findings


def _runs(mask: npt.NDArray[np.bool_], minimum: int) -> list[tuple[int, int]]:
    runs, start = [], None
    for index, value in enumerate(mask.tolist()):
        if value and start is None:
            start = index
        elif not value and start is not None:
            if index - start >= minimum:
                runs.append((start, index))
            start = None
    if start is not None and mask.size - start >= minimum:
        runs.append((start, mask.size))
    return runs


def _spreads_and_volumes(
    cols: _Columns, symbol: str, th: QualityThresholds, *, has_spread: bool, has_volume: bool
) -> list[QualityFinding]:
    findings = []
    if not has_spread:
        findings.append(
            _finding(
                "SPREAD_ANOMALY",
                "INFO",
                1,
                "spread absent de la source : coûts à estimer par un autre jeu",
                symbol=symbol,
            )
        )
    else:
        zero = cols.spread == 0
        if zero.any():
            findings.append(
                _finding("SPREAD_ANOMALY", "WARNING", int(zero.sum()), "spread nul", symbol=symbol, times=cols.t[zero])
            )
        positive = cols.spread[cols.spread > 0]
        if positive.size:
            limit = float(np.median(positive)) * th.spread_max_median_multiple
            extreme = cols.spread > limit
            if extreme.any():
                findings.append(
                    _finding(
                        "SPREAD_ANOMALY",
                        "WARNING",
                        int(extreme.sum()),
                        f"spread au-delà de {th.spread_max_median_multiple} fois la médiane",
                        symbol=symbol,
                        times=cols.t[extreme],
                    )
                )
    if not has_volume:
        findings.append(_finding("VOLUME_ANOMALY", "INFO", 1, "volume absent de la source", symbol=symbol))
        return findings
    zero_volume = cols.volume == 0
    if zero_volume.any():
        findings.append(
            _finding(
                "VOLUME_ANOMALY",
                "INFO",
                int(zero_volume.sum()),
                "barres sans tick",
                symbol=symbol,
                times=cols.t[zero_volume],
            )
        )
    active = cols.volume[cols.volume > 0]
    if active.size:
        extreme = cols.volume > float(np.median(active)) * th.volume_max_median_multiple
        if extreme.any():
            findings.append(
                _finding(
                    "VOLUME_ANOMALY",
                    "INFO",
                    int(extreme.sum()),
                    f"volume au-delà de {th.volume_max_median_multiple} fois la médiane",
                    symbol=symbol,
                    times=cols.t[extreme],
                )
            )
    return findings


def _coverage(
    cols: _Columns, step: int, period: tuple[datetime, datetime], symbol: str, th: QualityThresholds
) -> list[QualityFinding]:
    start, end = period
    tolerance = timedelta(days=th.coverage_tolerance_days)
    first, last = _utc(int(cols.t[0])), _utc(int(cols.t[-1]) + step)
    problems = []
    if first - start > tolerance:
        problems.append(f"début à {first.isoformat()} au lieu de {start.isoformat()}")
    if end - last > tolerance:
        problems.append(f"fin à {last.isoformat()} au lieu de {end.isoformat()}")
    if not problems:
        return []
    return [_finding("COVERAGE", "WARNING", len(problems), " ; ".join(problems), symbol=symbol)]
