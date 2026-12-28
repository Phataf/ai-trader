"""Producteur du calendrier officiel intérimaire (ADR 0046, § 3, 4, 7 et 8 ; critère T1).

Données FICTIVES (``tests/calendar_samples.py``) ; aucune page lue, aucun réseau, aucune lecture d'EURUSD.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator, Mapping
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from tests import calendar_samples as cs
from traderia.collect.calendar import CalendarRefusal, load_official_calendar
from traderia.collect.calendar import official as official_module
from traderia.collect.calendar.official import CalendarImportanceTable, parse_importance_table
from traderia.core.contracts.documents import CALENDAR_VERIFICATION_STATEMENT, CalendarVerification
from traderia.core.contracts.market import ScheduledRelease, ScheduledReleaseList
from traderia.core.signing import seal

OWNER = Ed25519PrivateKey.generate()
GATE = Ed25519PrivateKey.generate()
KEYS: dict[str, Ed25519PublicKey] = {"owner-2027": OWNER.public_key(), "gate-2027": GATE.public_key()}
SKEW = timedelta(seconds=5)
CONFIG = Path(__file__).resolve().parents[2] / "config" / "calendar"


class Setup:
    """Arborescence d'un essai : liste, table et dossier des vérifications signées."""

    def __init__(self, root: Path, model: ScheduledReleaseList | None = None, table: bytes | None = None) -> None:
        self.root = root
        self.table = cs.table_bytes() if table is None else table
        self.model = cs.release_list(table=self.table) if model is None else model
        self.list_path = cs.write(root / "eurusd-official.yaml", cs.list_bytes(self.model))
        self.table_path = cs.write(root / "importance-eurusd.yaml", self.table)
        self.verifications = root / "verifications"
        self.verifications.mkdir(exist_ok=True)

    def verify(self, *, name: str = "v.json", key: str = "owner-2027", **over: Any) -> CalendarVerification:
        producers = tuple(sorted(s.producer for s in self.model.sources))
        fields: dict[str, Any] = {
            "verification_id": UUID(int=len(list(self.verifications.iterdir())) + 1),
            "verified_at": cs.NOW - timedelta(hours=1),
            "list_id": self.model.list_id,
            "list_version": self.model.version,
            "list_sha256": cs.sha256(self.list_path.read_bytes()),
            "importance_table_version": "1.0.0",
            "importance_table_sha256": cs.sha256(self.table),
            "producers_checked": producers,
            "statement": CALENDAR_VERIFICATION_STATEMENT,
        }
        fields.update(over)
        doc = CalendarVerification(**fields)
        private = OWNER if key.startswith("owner") else GATE
        envelope = seal(doc, private, key, doc.verified_at)
        (self.verifications / name).write_text(envelope.model_dump_json(), encoding="utf-8")
        return doc

    def load(self, now: datetime = cs.NOW, keys: Mapping[str, Ed25519PublicKey] = KEYS) -> Any:
        return load_official_calendar(
            list_path=self.list_path, table_path=self.table_path, verification_dir=self.verifications,
            public_keys=keys, now=now, clock_skew=SKEW,
        )  # fmt: skip


def refused(setup: Setup, reason: CalendarRefusal, now: datetime = cs.NOW) -> None:
    outcome = setup.load(now)
    assert outcome.calendar is None
    assert outcome.refusal is reason, outcome.detail


# --- lecture valable --------------------------------------------------------------------------------------------------


def test_a_valid_verified_list_is_read_with_the_signed_verification_time(tmp_path: Path) -> None:
    s = Setup(tmp_path)
    doc = s.verify()
    outcome = s.load()
    assert outcome.refusal is None and outcome.calendar is not None
    assert outcome.calendar.verified_at == doc.verified_at
    assert outcome.calendar.release_list == s.model
    assert outcome.calendar.list_sha256 == cs.sha256(s.list_path.read_bytes())


def test_an_empty_covered_and_verified_list_is_read(tmp_path: Path) -> None:
    start, end = datetime(2027, 2, 3, tzinfo=UTC), datetime(2027, 2, 27, tzinfo=UTC)
    s = Setup(tmp_path, cs.release_list([], valid_from=start, valid_until=end))
    s.verify()
    outcome = s.load()
    assert outcome.calendar is not None and outcome.calendar.release_list.releases == ()


# --- fichiers et schémas ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("missing", ["list", "table"])
def test_a_missing_file_gives_no_capture(tmp_path: Path, missing: str) -> None:
    s = Setup(tmp_path)
    s.verify()
    (s.list_path if missing == "list" else s.table_path).unlink()
    refused(s, CalendarRefusal.FILE_MISSING)


@pytest.mark.parametrize(
    "text",
    ["version: 1.0.0\nunknown: 1\n", "a: 1\na: 2\n", "- not a mapping\n", ": : :\n"],
    ids=["unknown-field", "duplicate-key", "not-a-mapping", "not-yaml"],
)
def test_an_invalid_list_schema_gives_no_capture(tmp_path: Path, text: str) -> None:
    s = Setup(tmp_path)
    s.list_path.write_text(text, encoding="utf-8")
    s.verify()
    refused(s, CalendarRefusal.SCHEMA_INVALID)


def test_an_invalid_table_schema_gives_no_capture(tmp_path: Path) -> None:
    rows = dict(cs.IMPORTANCE_V1)
    del rows["US_CPI"]
    table = cs.table_bytes(rows=rows)
    s = Setup(tmp_path, table=table)
    s.verify()
    refused(s, CalendarRefusal.SCHEMA_INVALID)


def test_the_list_must_name_the_table_it_applies(tmp_path: Path) -> None:
    s = Setup(tmp_path, cs.release_list(table=b"another table"))
    s.verify()
    refused(s, CalendarRefusal.TABLE_SHA_MISMATCH)


def test_every_release_importance_comes_from_the_table(tmp_path: Path) -> None:
    rows = {**cs.IMPORTANCE_V1, "US_CPI": "MODERATE"}
    table = cs.table_bytes(rows=rows)
    s = Setup(tmp_path, cs.release_list(table=table), table=table)
    s.verify()
    refused(s, CalendarRefusal.IMPORTANCE_MISMATCH)


# --- fuseaux et conversion UTC ----------------------------------------------------------------------------------------


def _spring(extra: list[ScheduledRelease]) -> ScheduledReleaseList:
    start = datetime(2027, 2, 15, tzinfo=UTC)
    return cs.release_list(
        [*cs.core_monthly(date(2027, 3, 1), 2), *extra], valid_from=start, valid_until=start + timedelta(days=90)
    )


def _autumn(extra: list[ScheduledRelease]) -> ScheduledReleaseList:
    start = datetime(2027, 9, 15, tzinfo=UTC)
    return cs.release_list(
        [*cs.core_monthly(date(2027, 10, 1), 2), *extra], valid_from=start, valid_until=start + timedelta(days=90)
    )


def _at(category: str, day: date, at: time, utc: datetime) -> ScheduledRelease:
    return cs.exact(category, day, at, key=f"t.{category.lower()}.{day:%m%d}", window_start_utc=utc, window_end_utc=utc)


SPRING = [  # passage américain le 2027-03-14, européen le 2027-03-28
    ("US_PPI", date(2027, 3, 11), time(8, 30), datetime(2027, 3, 11, 13, 30, tzinfo=UTC)),
    ("US_PPI", date(2027, 3, 18), time(8, 30), datetime(2027, 3, 18, 12, 30, tzinfo=UTC)),
    ("ECB_DECISION", date(2027, 3, 18), time(14, 15), datetime(2027, 3, 18, 13, 15, tzinfo=UTC)),
    ("ECB_DECISION", date(2027, 4, 15), time(14, 15), datetime(2027, 4, 15, 12, 15, tzinfo=UTC)),
]
AUTUMN = [  # passage européen le 2027-10-31, américain le 2027-11-07
    ("ECB_DECISION", date(2027, 10, 28), time(14, 15), datetime(2027, 10, 28, 12, 15, tzinfo=UTC)),
    ("ECB_DECISION", date(2027, 11, 4), time(14, 15), datetime(2027, 11, 4, 13, 15, tzinfo=UTC)),
    ("US_PPI", date(2027, 11, 4), time(8, 30), datetime(2027, 11, 4, 12, 30, tzinfo=UTC)),
    ("US_PPI", date(2027, 11, 11), time(8, 30), datetime(2027, 11, 11, 13, 30, tzinfo=UTC)),
]


@pytest.mark.parametrize(("season", "cases"), [("spring", SPRING), ("autumn", AUTUMN)])
def test_summer_time_changes_give_the_expected_utc_times(tmp_path: Path, season: str, cases: list[Any]) -> None:
    build = _spring if season == "spring" else _autumn
    model = build([_at(*case) for case in cases])
    s = Setup(tmp_path, model)
    s.verify(verified_at=model.valid_from + timedelta(days=30))
    outcome = s.load(now=model.valid_from + timedelta(days=30, hours=1))
    assert outcome.refusal is None, outcome.detail


@pytest.mark.parametrize("case", [*SPRING, *AUTUMN], ids=lambda c: f"{c[0]}-{c[1]}")
def test_a_utc_time_off_by_one_hour_is_refused(tmp_path: Path, case: tuple[Any, ...]) -> None:
    category, day, at, utc = case
    build = _spring if day.month in (3, 4) else _autumn
    model = build([_at(category, day, at, utc + timedelta(hours=1))])
    s = Setup(tmp_path, model)
    s.verify(verified_at=model.valid_from + timedelta(days=30))
    refused(s, CalendarRefusal.UTC_MISMATCH, now=model.valid_from + timedelta(days=30, hours=1))


def _day(day: date, start: datetime, hours: int) -> ScheduledRelease:
    return cs.exact(
        "DE_CPI_PRELIMINARY", day, time(0, 0), key=f"t.de-cpi.{day:%m%d}", time_precision="DAY", local_start=None,
        window_start_utc=start, window_end_utc=start + timedelta(hours=hours),
    )  # fmt: skip


def test_a_day_window_is_the_civil_day_in_the_publisher_time_zone(tmp_path: Path) -> None:
    releases = [
        _day(date(2027, 3, 30), datetime(2027, 3, 29, 22, tzinfo=UTC), 24),
        _day(date(2027, 3, 28), datetime(2027, 3, 27, 23, tzinfo=UTC), 23),  # jour du passage à l'heure d'été
    ]
    model = _spring(releases)
    s = Setup(tmp_path, model)
    s.verify(verified_at=model.valid_from + timedelta(days=30))
    assert s.load(now=model.valid_from + timedelta(days=30, hours=1)).refusal is None


def test_a_day_window_in_the_vps_or_utc_day_is_refused(tmp_path: Path) -> None:
    model = _spring([_day(date(2027, 3, 30), datetime(2027, 3, 30, tzinfo=UTC), 24)])
    s = Setup(tmp_path, model)
    s.verify(verified_at=model.valid_from + timedelta(days=30))
    refused(s, CalendarRefusal.UTC_MISMATCH, now=model.valid_from + timedelta(days=30, hours=1))


def test_a_range_window_matches_its_published_local_times(tmp_path: Path) -> None:
    good = cs.exact(
        "ECB_DECISION", date(2027, 3, 18), time(14, 45), key="t.ecb.press", time_precision="RANGE",
        local_end=time(15, 45), window_start_utc=datetime(2027, 3, 18, 13, 45, tzinfo=UTC),
        window_end_utc=datetime(2027, 3, 18, 14, 45, tzinfo=UTC),
    )  # fmt: skip
    model = _spring([good])
    s = Setup(tmp_path, model)
    s.verify(verified_at=model.valid_from + timedelta(days=30))
    assert s.load(now=model.valid_from + timedelta(days=30, hours=1)).refusal is None


def test_an_unknown_time_zone_invalidates_the_list(tmp_path: Path) -> None:
    release = cs.exact("US_PPI", date(2027, 1, 14), time(8, 30), time_zone="Mars/Olympus_Mons")
    sources = (cs.source("BLS", time_zone="Mars/Olympus_Mons"), cs.source("EUROSTAT"))
    model = cs.release_list(
        [r for r in cs.core_monthly(date(2027, 1, 1), 3) if r.producer != "BLS"] + [release],
        sources=sources,
        residual=("US_EMPLOYMENT", "US_CPI"),
    )
    s = Setup(tmp_path, model)
    s.verify()
    refused(s, CalendarRefusal.TIMEZONE_UNKNOWN)


def test_a_non_existent_local_time_is_refused(tmp_path: Path) -> None:
    gap = datetime(2027, 3, 14, 7, 30, tzinfo=UTC)  # 02:30 n'existe pas à New York le 2027-03-14
    model = _spring([_at("US_PPI", date(2027, 3, 14), time(2, 30), gap)])
    s = Setup(tmp_path, model)
    s.verify(verified_at=model.valid_from + timedelta(days=30))
    refused(s, CalendarRefusal.UTC_MISMATCH, now=model.valid_from + timedelta(days=30, hours=1))


# --- vraisemblance et validité ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("category", ["US_EMPLOYMENT", "US_CPI", "EA_HICP_FLASH"])
def test_a_full_month_without_a_core_release_is_implausible(tmp_path: Path, category: str) -> None:
    releases = [
        r for r in cs.core_monthly(date(2027, 1, 1), 3) if not (r.category == category and r.local_date.month == 2)
    ]
    s = Setup(tmp_path, cs.release_list(releases))
    s.verify()
    refused(s, CalendarRefusal.IMPLAUSIBLE)


def test_now_outside_the_validity_gives_no_capture(tmp_path: Path) -> None:
    s = Setup(tmp_path)
    s.verify(verified_at=cs.VALID_UNTIL - timedelta(hours=1))
    refused(s, CalendarRefusal.OUT_OF_VALIDITY, now=cs.VALID_UNTIL + timedelta(minutes=1))
    s2 = Setup(tmp_path / "before")
    s2.verify(verified_at=cs.VALID_FROM - timedelta(hours=2))
    refused(s2, CalendarRefusal.OUT_OF_VALIDITY, now=cs.VALID_FROM - timedelta(hours=1))


# --- vérification signée ----------------------------------------------------------------------------------------------


def test_no_signed_verification_gives_no_capture(tmp_path: Path) -> None:
    s = Setup(tmp_path)
    refused(s, CalendarRefusal.VERIFICATION_MISSING)
    s.verifications.rmdir()
    refused(s, CalendarRefusal.VERIFICATION_MISSING)


def test_a_verification_older_than_24_hours_gives_no_capture(tmp_path: Path) -> None:
    s = Setup(tmp_path)
    s.verify(verified_at=cs.NOW - timedelta(hours=24))
    assert s.load().refusal is None
    s.verify(name="w.json", verified_at=cs.NOW - timedelta(hours=24, seconds=1))
    (s.verifications / "v.json").unlink()
    refused(s, CalendarRefusal.VERIFICATION_STALE)


def test_a_verification_dated_in_the_future_gives_no_capture(tmp_path: Path) -> None:
    s = Setup(tmp_path)
    s.verify(verified_at=cs.NOW + SKEW)
    assert s.load().refusal is None
    (s.verifications / "v.json").unlink()
    s.verify(verified_at=cs.NOW + SKEW + timedelta(seconds=1))
    refused(s, CalendarRefusal.VERIFICATION_FUTURE)


@pytest.mark.parametrize(
    "over",
    [
        {"list_version": "1.0.1"},
        {"list_id": UUID("01940000-0000-7000-8000-00000000ffff")},
        {"importance_table_version": "2.0.0"},
        {"producers_checked": ("BLS",)},
    ],
    ids=["list-version", "list-id", "table-version", "producers"],
)
def test_a_verification_of_another_version_gives_no_capture(tmp_path: Path, over: dict[str, Any]) -> None:
    s = Setup(tmp_path)
    s.verify(**over)
    refused(s, CalendarRefusal.VERIFICATION_MISMATCH)


def test_a_modified_list_or_table_no_longer_matches_its_signature(tmp_path: Path) -> None:
    s = Setup(tmp_path)
    s.verify()
    s.list_path.write_bytes(s.list_path.read_bytes() + b"\n# retouche\n")
    refused(s, CalendarRefusal.LIST_SHA_MISMATCH)
    s2 = Setup(tmp_path / "table")
    s2.verify(importance_table_sha256="00" * 32)
    refused(s2, CalendarRefusal.TABLE_SHA_MISMATCH)


def test_the_latest_signed_verification_governs(tmp_path: Path) -> None:
    s = Setup(tmp_path)
    s.verify(name="old.json", verified_at=cs.NOW - timedelta(hours=3))
    s.verify(name="new.json", verified_at=cs.NOW - timedelta(hours=1), list_version="1.0.1")
    refused(s, CalendarRefusal.VERIFICATION_MISMATCH)


@pytest.mark.parametrize("kind", ["tampered", "gate-key", "unknown-key", "not-json"])
def test_any_invalid_signed_document_gives_no_capture(tmp_path: Path, kind: str) -> None:
    s = Setup(tmp_path)
    s.verify()
    bad = s.verifications / "bad.json"
    if kind == "tampered":
        bad.write_text(
            (s.verifications / "v.json").read_text(encoding="utf-8").replace('"1.0.0"', '"9.9.9"', 1),
            encoding="utf-8",
        )
    elif kind == "gate-key":
        text = (s.verifications / "v.json").read_text(encoding="utf-8")
        bad.write_text(text.replace("owner-2027", "gate-2027"), encoding="utf-8")
    elif kind == "unknown-key":
        text = (s.verifications / "v.json").read_text(encoding="utf-8")
        bad.write_text(text.replace("owner-2027", "owner-2099"), encoding="utf-8")
    else:
        bad.write_text("{ pas du json", encoding="utf-8")
    refused(s, CalendarRefusal.VERIFICATION_INVALID)


# --- aucune exception silencieuse, aucun réseau -----------------------------------------------------------------------


class _BrokenKeys(Mapping[str, Ed25519PublicKey]):
    def __getitem__(self, key: str) -> Ed25519PublicKey:
        raise RuntimeError("panne inattendue du trousseau")

    def __contains__(self, key: object) -> bool:
        return True

    def __iter__(self) -> Iterator[str]:
        return iter(())

    def __len__(self) -> int:
        return 1


def test_an_unexpected_error_propagates_and_is_never_turned_into_a_capture(tmp_path: Path) -> None:
    s = Setup(tmp_path)
    s.verify()
    with pytest.raises(RuntimeError, match="trousseau"):
        s.load(keys=_BrokenKeys())


def test_the_producer_imports_nothing_that_reaches_the_network() -> None:
    tree = ast.parse(Path(official_module.__file__).read_text(encoding="utf-8"))
    names = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    names |= {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    forbidden = ("httpx", "urllib", "socket", "http", "requests", "traderia.sources", "traderia.mt5")
    assert not [m for m in names if m.split(".")[0] in forbidden or m.startswith(forbidden)]


# --- table d'importance livrée ----------------------------------------------------------------------------------------


def test_the_shipped_importance_table_is_the_adr_table_v1() -> None:
    table = parse_importance_table((CONFIG / "importance-eurusd.yaml").read_bytes())
    assert isinstance(table, CalendarImportanceTable)
    assert table.version == "1.0.0"
    assert dict(table.rows) == cs.IMPORTANCE_V1


def test_no_real_release_list_is_shipped() -> None:
    assert not (CONFIG / "eurusd-official.yaml").exists()
