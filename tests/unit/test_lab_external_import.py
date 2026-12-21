"""Importeur commun des historiques externes (``traderia.lab.data.external``) : gabarits déclaratifs, conventions
horaires, fusion Bid et Ask en barres Bid avec spread en points, retrait borné des barres plates des fermetures,
droits, provenance et intégrité. Toutes les données sont fictives et générées par le test."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from traderia.core.contracts import DataOrigin
from traderia.core.contracts.lab import DatasetLicence, QualityFinding
from traderia.core.ports import FixedClock
from traderia.lab.data import CsvFormatError, DatasetCatalog, IntegrityError, LabDataError, TimeBasis
from traderia.lab.data.external import (
    CsvLayout,
    ExternalSource,
    SideRow,
    TimeConvention,
    bid_ask_candles_layout,
    compact_semicolon_layout,
    drop_flat_closed_bars,
    import_external_bars,
    merge_bid_ask,
    read_layout_csv,
    removable_flat_runs,
)

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
POINT = Decimal("0.00001")
QUARTER = timedelta(minutes=15)
BID_HEADER = "Gmt time,Open,High,Low,Close,Volume"


def licence(**changes: Any) -> DatasetLicence:
    base: dict[str, Any] = {
        "licence": "données fictives de test",
        "evidence": "tests/unit/test_lab_external_import.py",
        "checked_at": NOW,
        "checked_by": "OWNER",
        "research_use": True,
        "storage": True,
    }
    return DatasetLicence.model_validate({**base, **changes})


def utc(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=UTC)


def naive(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute)  # noqa: DTZ001 - heure locale de la source, voulue


@dataclass(frozen=True, slots=True)
class Candle:
    at: datetime
    o: Decimal
    h: Decimal
    low: Decimal
    c: Decimal
    volume: Decimal


def moving(at: datetime, index: int) -> Candle:
    """Bougie Bid fictive qui bouge (jamais plate) ; prix à cinq décimales."""
    o = Decimal("1.03000") + Decimal("0.00010") * (index % 7)
    c = o + Decimal("0.00005")
    return Candle(at, o, c + Decimal("0.00003"), o - Decimal("0.00003"), c, Decimal(10 + index % 5))


def flat(at: datetime, price: Decimal) -> Candle:
    return Candle(at, price, price, price, price, Decimal(0))


def series(start: datetime, count: int) -> list[Candle]:
    return [moving(start + QUARTER * i, i) for i in range(count)]


def ask_of(bid: Candle, open_points: int = 12, close_points: int = 15) -> Candle:
    o = bid.o + POINT * open_points
    c = bid.c + POINT * close_points
    widest = POINT * max(open_points, close_points)
    return Candle(bid.at, o, max(bid.h + widest, o, c), min(bid.low + POINT * open_points, o, c), c, bid.volume)


def candle_line(candle: Candle) -> str:
    return f"{candle.at:%d.%m.%Y %H:%M:%S}.000,{candle.o},{candle.h},{candle.low},{candle.c},{candle.volume}"


def write_candles(path: Path, candles: Iterable[Candle], header: str = BID_HEADER) -> Path:
    path.write_text("\n".join([header, *map(candle_line, candles)]) + "\n", encoding="utf-8")
    return path


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def checks(findings: Iterable[QualityFinding]) -> set[tuple[str, str]]:
    return {(f.check, f.severity) for f in findings}


def weekday_week() -> list[Candle]:
    """Du lundi 2025-01-06 00:00 UTC au vendredi 2025-01-10 21:45 UTC, sans fermeture."""
    return series(utc(2025, 1, 6), 4 * 24 * 4 + 22 * 4)


def bid_ask_files(tmp_path: Path, bid: Sequence[Candle], ask: Sequence[Candle]) -> ExternalSource:
    raw = tmp_path / "raw"
    raw.mkdir(exist_ok=True)
    return ExternalSource(
        symbol="EURUSD",
        bid_path=write_candles(raw / "EURUSD_M15_bid.csv", bid),
        ask_path=write_candles(raw / "EURUSD_M15_ask.csv", ask),
    )


def import_sample(tmp_path: Path, catalog: DatasetCatalog, source: ExternalSource, **changes: Any) -> Any:
    files = [source.bid_path, *([source.ask_path] if source.ask_path else [])]
    options: dict[str, Any] = {
        "dataset_id": "ext-test-m15",
        "version": "1.0.0",
        "title": "Barres M15 fictives",
        "timeframe": "M15",
        "account_ref": "ext-test",
        "price_source": "ext-test-bid",
        "bid_layout": bid_ask_candles_layout("BID"),
        "ask_layout": bid_ask_candles_layout("ASK") if source.ask_path else None,
        "time_convention": TimeConvention("UTC"),
        "point": POINT,
        "licence": licence(),
        "source_ref": "fichiers fictifs générés par le test",
        "clock": FixedClock(NOW),
        "expected_sha256": {path.name: sha256(path) for path in files},
    }
    options.update(changes)
    return import_external_bars(catalog, [source], **options)


# --- conventions horaires -----------------------------------------------------------------------------------------


def test_fixed_offset_has_no_daylight_saving() -> None:
    est = TimeConvention("FIXED_OFFSET", -5)
    assert est.to_utc(naive(2025, 1, 6, 0, 0)) == utc(2025, 1, 6, 5, 0)
    assert est.to_utc(naive(2025, 7, 7, 0, 0)) == utc(2025, 7, 7, 5, 0)
    assert est.to_utc(naive(2025, 3, 9, 2, 30)) == utc(2025, 3, 9, 7, 30)  # jamais d'heure inexistante
    assert "UTC-5" in est.describe()
    assert TimeConvention("UTC").to_utc(naive(2025, 1, 6)) == utc(2025, 1, 6)


def test_server_new_york_offset_matches_the_existing_time_basis() -> None:
    convention, basis = TimeConvention("SERVER_NY_OFFSET", 7), TimeBasis("SERVER_NY_OFFSET", 7)
    for day in (naive(2025, 3, 9), naive(2025, 11, 2)):  # changements d'heure américains
        for minute in range(0, 24 * 60, 15):
            moment = day + timedelta(minutes=minute)
            assert convention.to_utc(moment) == basis.to_utc(moment)
    assert convention.describe() == basis.describe()


@pytest.mark.parametrize(
    ("kind", "offset", "message"),
    [("UTC", 3, "aucun décalage"), ("FIXED_OFFSET", 0, "UTC"), ("FIXED_OFFSET", 15, "hors plage")],
)
def test_time_conventions_are_declared_not_guessed(kind: Any, offset: int, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        TimeConvention(kind, offset)


# --- gabarits -----------------------------------------------------------------------------------------------------


def test_mid_prices_are_refused_in_this_increment() -> None:
    with pytest.raises(ValueError, match="moyen"):
        bid_ask_candles_layout("MID")  # type: ignore[arg-type]


def test_a_layout_declares_every_price_role() -> None:
    with pytest.raises(ValueError, match="close"):
        CsvLayout(
            name="incomplet",
            delimiter=",",
            header=("t", "o", "h", "l"),
            columns=("time", "open", "high", "low"),
            time_formats=("%Y-%m-%d %H:%M:%S",),
            side="BID",
        )


@pytest.mark.parametrize(
    "header",
    [
        "Gmt time,Open,High,Low,Close,Volume,Extra",  # colonne inconnue
        "Gmt time,Open,High,Low,Volume",  # colonne manquante
        "",
    ],
)
def test_unexpected_headers_are_refused(tmp_path: Path, header: str) -> None:
    path = write_candles(tmp_path / "bid.csv", series(utc(2025, 1, 6), 2), header=header)
    with pytest.raises(CsvFormatError):
        read_layout_csv(path, bid_ask_candles_layout("BID"), TimeConvention("UTC"))


def test_bad_rows_are_counted_and_a_bom_is_accepted(tmp_path: Path) -> None:
    good = [candle_line(c) for c in series(utc(2025, 1, 6), 2)]
    lines = [
        good[0],
        "2025-01-06 00:15:00,1.03,1.04,1.02,1.03,1",  # format de date hors de la liste fermée
        "06.01.2025 00:30:00.000,abc,1.04,1.02,1.03,1",  # nombre illisible
        "06.01.2025 00:45:00.000,1.03,1.02,1.04,1.03,1",  # plus haut sous le plus bas
        good[1],
    ]
    path = tmp_path / "bid.csv"
    path.write_text("\ufeff" + "\n".join([BID_HEADER, *lines]) + "\n", encoding="utf-8")
    parsed = read_layout_csv(path, bid_ask_candles_layout("BID"), TimeConvention("UTC"))
    assert parsed.rows_read == 5
    assert [row.at for row in parsed.rows] == [utc(2025, 1, 6, 0, 0), utc(2025, 1, 6, 0, 15)]
    assert [issue.line for issue in parsed.issues] == [3, 4, 5]
    assert parsed.rows[0].open == Decimal("1.03000")  # décimal exact, jamais arrondi


def test_compact_semicolon_layout_reads_a_fixed_offset_source(tmp_path: Path) -> None:
    path = tmp_path / "EURUSD_M1.csv"
    path.write_text("20250106 000000;1.03000;1.03010;1.02990;1.03005;0\n", encoding="utf-8")
    parsed = read_layout_csv(path, compact_semicolon_layout(), TimeConvention("FIXED_OFFSET", -5))
    assert parsed.rows_read == 1
    assert parsed.rows[0].at == utc(2025, 1, 6, 5, 0)
    assert compact_semicolon_layout().side == "BID"


# --- fusion Bid et Ask --------------------------------------------------------------------------------------------


def test_spread_is_the_widest_of_open_and_close_in_points() -> None:
    bid = series(utc(2025, 1, 6), 2)
    ask = [ask_of(bid[0], open_points=12, close_points=15), ask_of(bid[1], open_points=20, close_points=10)]
    merged = merge_bid_ask(
        to_rows(bid), to_rows(ask), symbol="EURUSD", timeframe="M15", account_ref="ext-test", point=POINT
    )
    assert [bar.spread_points for bar in merged.bars] == [15, 20]
    assert [bar.open for bar in merged.bars] == [bid[0].o, bid[1].o]  # barres Bid, comme MetaTrader 5
    assert all(bar.data_origin is DataOrigin.EXTERNAL_HISTORICAL for bar in merged.bars)
    assert merged.issues == []


def test_orphans_crossed_quotes_and_fractional_spreads_are_counted_not_fixed() -> None:
    bid = series(utc(2025, 1, 6), 5)
    ask = [ask_of(c) for c in bid]
    ask[1] = Candle(bid[1].at, bid[1].o - POINT, bid[1].h, bid[1].low - POINT, bid[1].c, bid[1].volume)  # ask < bid
    ask[2] = Candle(
        bid[2].at, bid[2].o + POINT * Decimal("1.5"), bid[2].h + POINT * 2, bid[2].low, bid[2].c + POINT, bid[2].volume
    )  # écart non entier en points
    del ask[3]  # barre Bid orpheline
    merged = merge_bid_ask(
        to_rows(bid), to_rows(ask), symbol="EURUSD", timeframe="M15", account_ref="ext-test", point=POINT
    )
    assert [bar.open_time_utc for bar in merged.bars] == [bid[0].at, bid[4].at]
    reasons = " | ".join(issue.reason for issue in merged.issues)
    assert len(merged.issues) == 3
    assert "ask < bid" in reasons
    assert "non entier" in reasons
    assert "orpheline" in reasons


def test_the_point_is_a_required_positive_parameter() -> None:
    bid = series(utc(2025, 1, 6), 1)
    with pytest.raises(ValueError, match="point"):
        merge_bid_ask(
            to_rows(bid),
            to_rows([ask_of(bid[0])]),
            symbol="EURUSD",
            timeframe="M15",
            account_ref="ext-test",
            point=Decimal(0),
        )


def to_rows(candles: Sequence[Candle]) -> list[SideRow]:
    return [
        SideRow(line=i + 2, at=c.at, open=c.o, high=c.h, low=c.low, close=c.c, volume=c.volume)
        for i, c in enumerate(candles)
    ]


# --- barres plates des fermetures ---------------------------------------------------------------------------------


def weekend_with_filler(start: datetime, filler_from: datetime, filler_to: datetime, end: datetime) -> list[Candle]:
    """Bougies qui bougent, sauf de ``filler_from`` (inclus) à ``filler_to`` (exclu) : barres plates à volume nul."""
    candles: list[Candle] = []
    moment, index = start, 0
    while moment < end:
        if filler_from <= moment < filler_to:
            candles.append(flat(moment, candles[-1].c))
        else:
            candles.append(moving(moment, index))
        moment, index = moment + QUARTER, index + 1
    return candles


def bars_and_volumes(candles: Sequence[Candle]) -> tuple[list[Any], list[Decimal]]:
    merged = merge_bid_ask(
        to_rows(candles),
        to_rows([ask_of(c) for c in candles]),
        symbol="EURUSD",
        timeframe="M15",
        account_ref="ext-test",
        point=POINT,
    )
    assert merged.issues == []
    return merged.bars, merged.volumes


FRIDAY_16 = utc(2025, 1, 10, 16)
FRIDAY_22 = utc(2025, 1, 10, 22)
SUNDAY_22 = utc(2025, 1, 12, 22)
MONDAY_02 = utc(2025, 1, 13, 2)


def test_a_weekend_filler_run_is_removed_whole_and_reported() -> None:
    candles = weekend_with_filler(FRIDAY_16, FRIDAY_22, SUNDAY_22, MONDAY_02)
    bars, volumes = bars_and_volumes(candles)
    runs = removable_flat_runs(bars, volumes)
    assert len(runs) == 1 and len(runs[0]) == 48 * 4
    assert all(bars[i].open_time_utc.weekday() in (4, 5, 6) for i in runs[0])
    assert any(bars[i].open_time_utc.weekday() == 5 for i in runs[0])  # au moins un samedi (OUT_OF_SESSION)
    removal = drop_flat_closed_bars(bars, volumes)
    assert removal.removed == 192 and removal.runs == 1 and removal.longest == 192
    assert FRIDAY_22 not in {bar.open_time_utc for bar in removal.kept}
    assert SUNDAY_22 in {bar.open_time_utc for bar in removal.kept}


@pytest.mark.parametrize(
    ("filler_from", "filler_to"),
    [
        (utc(2025, 1, 9, 12), SUNDAY_22),  # déborde sur le jeudi
        (FRIDAY_22, utc(2025, 1, 13, 1)),  # déborde jusqu'au lundi 01:00
        (utc(2025, 1, 8, 10), utc(2025, 1, 8, 14)),  # suite plate en semaine, sans samedi
    ],
)
def test_runs_that_overflow_or_miss_saturday_are_kept_whole(filler_from: datetime, filler_to: datetime) -> None:
    candles = weekend_with_filler(utc(2025, 1, 7), filler_from, filler_to, MONDAY_02)
    bars, volumes = bars_and_volumes(candles)
    assert removable_flat_runs(bars, volumes) == []
    removal = drop_flat_closed_bars(bars, volumes)
    kept = {bar.open_time_utc for bar in removal.kept}
    moment = filler_from
    while moment < filler_to:
        assert moment in kept
        moment += QUARTER


def test_a_sunday_flat_bar_after_the_reopening_is_kept() -> None:
    candles = weekend_with_filler(FRIDAY_16, FRIDAY_22, SUNDAY_22, MONDAY_02)
    reopen = next(i for i, c in enumerate(candles) if c.at == SUNDAY_22)
    candles[reopen + 2] = flat(candles[reopen + 2].at, candles[reopen + 1].c)  # dimanche 22:30, marché figé
    bars, volumes = bars_and_volumes(candles)
    kept = {bar.open_time_utc for bar in drop_flat_closed_bars(bars, volumes).kept}
    assert candles[reopen + 2].at in kept


def test_a_flat_bar_with_volume_is_never_removed() -> None:
    candles = weekend_with_filler(FRIDAY_16, FRIDAY_22, SUNDAY_22, MONDAY_02)
    saturday = next(i for i, c in enumerate(candles) if c.at == utc(2025, 1, 11, 12))
    candles[saturday] = Candle(
        candles[saturday].at,
        candles[saturday].o,
        candles[saturday].h,
        candles[saturday].low,
        candles[saturday].c,
        Decimal(1),
    )
    bars, volumes = bars_and_volumes(candles)
    runs = removable_flat_runs(bars, volumes)
    assert all(bars[i].open_time_utc != candles[saturday].at for run in runs for i in run)
    removal = drop_flat_closed_bars(bars, volumes)
    assert removal.runs == 2  # la barre à volume coupe la suite ; chaque morceau contient un samedi
    assert removal.removed == 192 - 1
    assert candles[saturday].at in {bar.open_time_utc for bar in removal.kept}


@pytest.mark.parametrize(
    ("filler_from", "filler_to", "removed"),
    [
        (utc(2025, 1, 10, 18), SUNDAY_22, True),  # commence le vendredi à 18:00 UTC pile
        (utc(2025, 1, 10, 17, 45), SUNDAY_22, False),  # commence un quart d'heure avant : gardée entière
        (FRIDAY_22, utc(2025, 1, 13), True),  # dernière barre ouverte le dimanche à 23:45
        (FRIDAY_22, utc(2025, 1, 13, 0, 15), False),  # va jusqu'à la barre du lundi 00:00 : gardée entière
    ],
)
def test_the_weekend_window_bounds_are_exact(filler_from: datetime, filler_to: datetime, removed: bool) -> None:
    candles = weekend_with_filler(FRIDAY_16, filler_from, filler_to, MONDAY_02)
    bars, volumes = bars_and_volumes(candles)
    removal = drop_flat_closed_bars(bars, volumes)
    expected = (filler_to - filler_from) // QUARTER
    assert removal.removed == (expected if removed else 0)
    assert removal.runs == (1 if removed else 0)


# --- import de bout en bout ---------------------------------------------------------------------------------------


def test_bid_ask_import_records_bid_bars_spread_provenance_and_notes(tmp_path: Path) -> None:
    bid = weekday_week()
    source = bid_ask_files(tmp_path, bid, [ask_of(c) for c in bid])
    catalog = DatasetCatalog(tmp_path / "catalog")
    descriptor, report = import_sample(tmp_path, catalog, source)
    assert descriptor.data_origin is DataOrigin.EXTERNAL_HISTORICAL
    assert descriptor.account_ref == "ext-test" and descriptor.price_source == "ext-test-bid"
    assert {f.path for f in descriptor.source_files} == {"EURUSD_M15_bid.csv", "EURUSD_M15_ask.csv"}
    assert descriptor.row_count == len(bid)
    assert descriptor.period_start == utc(2025, 1, 6)
    assert "UTC" in descriptor.time_basis
    assert "H-IMPORT-01" in descriptor.notes and "jamais une mesure XM" in descriptor.notes
    assert "ERROR" not in {f.severity for f in report.findings}
    assert report.content_sha256 == descriptor.content_sha256
    assert catalog.verify("ext-test-m15", "1.0.0") == []
    store = catalog.market_store("ext-test-m15", "1.0.0", FixedClock(NOW))
    first_close = utc(2025, 1, 6, 0, 15)
    external = store.as_of("bars", first_close, origins=[DataOrigin.EXTERNAL_HISTORICAL], symbol="EURUSD")
    assert external.num_rows == 1
    assert store.as_of("bars", NOW, origins=[DataOrigin.XM_REAL]).num_rows == 0


def test_bid_only_source_says_the_spread_is_not_measured(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    raw.mkdir()
    source = ExternalSource(symbol="EURUSD", bid_path=write_candles(raw / "EURUSD_M15_bid.csv", weekday_week()))
    descriptor, report = import_sample(tmp_path, DatasetCatalog(tmp_path / "catalog"), source)
    assert "spread non mesuré" in descriptor.notes
    assert ("SPREAD_ANOMALY", "WARNING") in checks(report.findings)


def test_weekend_filler_is_removed_before_the_quality_check(tmp_path: Path) -> None:
    bid = weekend_with_filler(utc(2025, 1, 6), FRIDAY_22, SUNDAY_22, utc(2025, 1, 17, 22))
    source = bid_ask_files(tmp_path, bid, [ask_of(c) for c in bid])
    descriptor, report = import_sample(tmp_path, DatasetCatalog(tmp_path / "catalog"), source)
    assert descriptor.row_count == len(bid) - 192
    assert "192 barres" in descriptor.notes and "1 suite" in descriptor.notes
    assert "OUT_OF_SESSION" not in {f.check for f in report.findings}


def test_keeping_the_filler_is_declared_and_every_removable_bar_is_out_of_session(tmp_path: Path) -> None:
    bid = weekend_with_filler(utc(2025, 1, 6), FRIDAY_22, SUNDAY_22, utc(2025, 1, 17, 22))
    source = bid_ask_files(tmp_path, bid, [ask_of(c) for c in bid])
    descriptor, report = import_sample(
        tmp_path, DatasetCatalog(tmp_path / "catalog"), source, keep_flat_closed_bars=True
    )
    assert descriptor.row_count == len(bid)
    assert "jeu d'étude, pas de backtest" in descriptor.notes
    saturday = [f for f in report.findings if f.check == "OUT_OF_SESSION"]
    assert len(saturday) == 1 and saturday[0].count == 24 * 4  # une seule définition de la fermeture


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"licence": licence(storage=False)}, "conservation"),
        ({"licence": licence(research_use=False)}, "recherche"),
        ({"licence": licence(checked_by="LAB_AGENT")}, "propriétaire"),
        ({"account_ref": "xm-demo-a"}, "jamais un compte XM"),
        ({"price_source": "xm-demo-bid"}, "jamais un flux XM"),
        ({"price_source": "ext-test"}, "côté"),
        ({"price_source": "ext-test-ask"}, "côté"),
        ({"ask_layout": bid_ask_candles_layout("BID")}, "Ask"),
        ({"bid_layout": bid_ask_candles_layout("ASK")}, "Bid"),
        ({"ask_layout": None}, "Ask"),
        ({"point": Decimal(0)}, "point"),
    ],
)
def test_rights_and_provenance_are_checked_before_reading(
    tmp_path: Path, changes: dict[str, Any], message: str
) -> None:
    bid = weekday_week()[:8]
    source = bid_ask_files(tmp_path, bid, [ask_of(c) for c in bid])
    with pytest.raises(LabDataError, match=message):
        import_sample(tmp_path, DatasetCatalog(tmp_path / "catalog"), source, **changes)
    assert not (tmp_path / "catalog" / "ext-test-m15").exists()


def test_checksum_mismatch_refuses_the_import_and_leaves_nothing(tmp_path: Path) -> None:
    bid = weekday_week()[:8]
    source = bid_ask_files(tmp_path, bid, [ask_of(c) for c in bid])
    catalog = DatasetCatalog(tmp_path / "catalog")
    expected = {"EURUSD_M15_bid.csv": sha256(source.bid_path), "EURUSD_M15_ask.csv": "0" * 64}
    with pytest.raises(IntegrityError, match=r"EURUSD_M15_ask\.csv"):
        import_sample(tmp_path, catalog, source, expected_sha256=expected)
    assert not (tmp_path / "catalog" / "ext-test-m15").exists()


def test_import_is_deterministic(tmp_path: Path) -> None:
    bid = weekday_week()
    source = bid_ask_files(tmp_path, bid, [ask_of(c) for c in bid])
    first, _ = import_sample(tmp_path, DatasetCatalog(tmp_path / "a"), source)
    second, _ = import_sample(tmp_path, DatasetCatalog(tmp_path / "b"), source)
    assert first.content_sha256 == second.content_sha256


@pytest.mark.parametrize(
    ("convention", "accepted"),
    [
        (TimeConvention("SERVER_NY_OFFSET", 7), False),
        (TimeConvention("UTC"), True),
        (TimeConvention("FIXED_OFFSET", -5), True),
    ],
)
def test_a_server_time_convention_is_refused_on_the_external_path(
    tmp_path: Path, convention: TimeConvention, accepted: bool
) -> None:
    """Une heure de serveur MT5 ne se convertit qu'avec une convention prouvée (garde H1), qui ne tourne que sur la voie
    HISTO-XM : refusée ici. UTC et un décalage fixe restent admis, déclarés d'après la documentation du fournisseur."""
    bid = weekday_week()[:8]
    source = bid_ask_files(tmp_path, bid, [ask_of(c) for c in bid])
    catalog = DatasetCatalog(tmp_path / "catalog")
    if accepted:
        descriptor, _ = import_sample(tmp_path, catalog, source, time_convention=convention)
        assert descriptor.row_count == len(bid)
        return
    with pytest.raises(LabDataError, match=r"convention prouvée \(H1\)"):
        import_sample(tmp_path, catalog, source, time_convention=convention)
    assert not (tmp_path / "catalog" / "ext-test-m15").exists()
