"""Corrections de la n° 153 (contrat d'écriture de la boucle v1.3, convenu avec les chantiers 1 et 5).

- **E1, paire rapport et issue** : l'issue est le marqueur de fin, publiée en dernier. Un rapport seul est « publication
  en cours » tant que son passage (l'horodatage de son nom) a au plus ``PUBLICATION_GRACE_SECONDS`` ; au-delà, c'est
  une anomalie, « issue absente ». Jamais « observé ».
- **E2, borne** : ``OBSERVATION_PASS_BOUND_SECONDS`` = 240, le nom et la valeur de la boucle ; le délai de publication
  lui est égal.
- **E3, types JSON** : clés en double et constantes ``NaN`` ou ``Infinity`` refusées ; ``data_origin`` limitée aux
  valeurs connues ; ``dlls_allowed`` booléen ou nul, ``terminal_build`` entier positif ou nul ; aucun booléen à la
  place d'un entier ; une issue au JSON valide mais hors format a son propre motif, ``ISSUE_INVALID``, au lieu de
  « preuve absente ». Les cas que les V22-C2 et V22-C3 retirent des tests existants sont repris ici, avec et sans
  rapport : jamais « observé », aucun niveau, jamais la dernière observation prouvée, motif ``ISSUE_INVALID``.
- **E4, archivage** : le sous-dossier ``archives`` est ignoré comme ``en-cours`` ; une alerte « archivage à prévoir »
  vient bien avant la limite de 5 000 entrées.

Toutes les fixtures sont synthétiques et portent la provenance ``SIMULATED``. Les constantes et valeurs nouvelles sont
lues dans le corps des tests : chacun échoue seul tant que le code manque.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.unit import test_api_observation_report as d11
from traderia.api import observation_series
from traderia.api.observation_report import observation_response
from traderia.api.observation_series import ObservationSeriesReader, ObservationSeriesSettings
from traderia.api.schemas import (
    Availability,
    ObservationFreshness,
    ObservationPassStatus,
    ObservationProof,
    ObservationRefusal,
    ObservationSeriesView,
    ResponseMeta,
)

pytestmark = pytest.mark.unit

# Aides recopiées de ``test_api_observation_series`` : ce fichier ne dépend pas de ses imports.
T0 = datetime(2026, 12, 20, 10, 0, 0, tzinfo=UTC)
PERIOD = timedelta(minutes=30)
RUN = timedelta(seconds=29)


def observed(**over: Any) -> dict[str, Any]:
    report: dict[str, Any] = {
        "result": "observé",
        "data_origin": "SIMULATED",
        "account": "compte de démo A",
        "controls": "contrôles 1 à 6 du texte n° 2 satisfaits au rattachement",
        "trading_rights": "lecture fictive",
        "authentication": "fictive",
        "account_trade_allowed": False,
        "dlls_allowed": False,
        "terminal_build": 6410,
        "symbols": "non lus : leur relevé demande un second feu vert",
        "attached": True,
        "account_checked": True,
        "balance_read": True,
    }
    report.update(over)
    return report


def refused(**over: Any) -> dict[str, Any]:
    report: dict[str, Any] = {
        "result": "refus",
        "data_origin": "SIMULATED",
        "palier": "terminal",
        "reasons": ["TERMINAL_DISCONNECTED"],
        "attached": True,
        "account_checked": False,
        "balance_read": False,
    }
    report.update(over)
    return report


def _iso7(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%S.%f") + "0Z"


def finished(start: datetime, code: int | None = 0) -> dict[str, Any]:
    begun = start + timedelta(milliseconds=437)
    return {
        "issue": "terminé",
        "code_sortie": code,
        "debut_utc": _iso7(begun),
        "fin_utc": _iso7(begun + RUN),
        "delai_s": 120,
        "attente_prudentielle_s": 60,
        "debut_attente_utc": _iso7(begun - timedelta(seconds=61)),
        "fin_attente_utc": _iso7(begun - timedelta(seconds=1)),
    }


def interrupted(start: datetime) -> dict[str, Any]:
    begun = start + timedelta(milliseconds=210)
    return {
        "issue": "interrompu",
        "code_sortie": None,
        "debut_utc": _iso7(begun),
        "fin_utc": _iso7(begun + timedelta(seconds=120)),
        "delai_s": 120,
        "processus_arretes": 1,
        "non_arretes": 0,
        "lanceur_termine": True,
        "attente_prudentielle_s": 60,
        "debut_attente_utc": _iso7(begun - timedelta(seconds=61)),
        "fin_attente_utc": _iso7(begun - timedelta(seconds=1)),
    }


def launcher_refusal() -> dict[str, Any]:
    return {
        "issue": "refusé",
        "motif": "AUTRE_PROCESSUS_PYTHON",
        "verification": "avant_attente",
        "processus": [{"pid": 4242, "image": "python.exe"}],
        "attente_prudentielle_s": 60,
        "debut_attente_utc": None,
        "fin_attente_utc": None,
    }


def stem(at: datetime) -> str:
    return "obs-a-" + at.strftime("%Y%m%dT%H%M%SZ")


def _bytes(content: dict[str, Any] | str | bytes) -> bytes:
    if isinstance(content, bytes):
        return content
    if isinstance(content, str):
        return content.encode("utf-8")
    return (json.dumps(content, ensure_ascii=True, indent=2) + "\n").encode("ascii")


class Folder:
    def __init__(self, root: Path) -> None:
        self.root = root / "demo-a"
        self.root.mkdir()
        self.sums = root / "SHA256SUMS.txt"

    def put(
        self,
        at: datetime,
        report: dict[str, Any] | str | bytes | None = None,
        issue: dict[str, Any] | str | bytes | None = None,
    ) -> None:
        if report is not None:
            (self.root / f"{stem(at)}.json").write_bytes(_bytes(report))
        if issue is not None:
            (self.root / f"{stem(at)}.issue.json").write_bytes(_bytes(issue))

    def proven(self, at: datetime) -> None:
        self.put(at, observed(), finished(at))

    def expect(self, names: list[str]) -> None:
        lines = [f"{hashlib.sha256((self.root / n).read_bytes()).hexdigest()} *{n}\n" for n in names]
        self.sums.write_text("".join(lines), encoding="ascii")

    def reader(self, *, period_minutes: int = 30, sums: bool = False) -> ObservationSeriesReader:
        return ObservationSeriesReader(
            ObservationSeriesSettings(self.root, period_minutes, self.sums if sums else None)
        )


def series(reader: ObservationSeriesReader, now: datetime) -> ObservationSeriesView:
    response = observation_response(
        ResponseMeta(generated_at=now, database=Availability.AVAILABLE, environment=None), reader
    )
    assert response.series is not None
    return response.series


@pytest.fixture
def folder(tmp_path: Path) -> Folder:
    return Folder(tmp_path)


@pytest.fixture
def files(tmp_path: Path) -> d11.Files:
    return d11.Files(tmp_path)


def _grace() -> int:
    grace: int = observation_series.PUBLICATION_GRACE_SECONDS
    return grace


def _status(name: str) -> ObservationPassStatus:
    return ObservationPassStatus(name)


def _refusal(name: str) -> ObservationRefusal:
    return ObservationRefusal(name)


# --- E2 : borne et délai -----------------------------------------------------------------------------------------


def test_publication_grace_equals_the_pass_bound_of_240_seconds() -> None:
    bound = observation_series.OBSERVATION_PASS_BOUND_SECONDS
    assert (_grace(), bound) == (240, 240)
    assert not hasattr(observation_series, "MAX_PASS_SECONDS")


@pytest.mark.parametrize("period_minutes", [15, 30, 240])
def test_late_after_two_periods_plus_240_seconds(folder: Folder, period_minutes: int) -> None:
    folder.proven(T0)
    view = series(folder.reader(period_minutes=period_minutes), T0 + timedelta(minutes=1))
    assert view.late_after_seconds == 2 * period_minutes * 60 + 240


# --- E1 : paire rapport et issue -----------------------------------------------------------------------------------


@pytest.mark.parametrize("after_seconds", [0, 10, 180, 240])
def test_report_alone_within_the_grace_is_publishing_never_proven(folder: Folder, after_seconds: int) -> None:
    folder.put(T0, observed(), None)
    view = series(folder.reader(), T0 + timedelta(seconds=after_seconds))
    latest = view.latest_attempt
    assert latest is not None
    assert latest.status is _status("PUBLISHING")
    assert latest.proof is None
    assert latest.refusals == ()
    assert latest.read is None
    assert view.latest_proven is None
    assert view.interrupted is False
    assert view.freshness is ObservationFreshness.NO_PROVEN


def test_report_alone_after_the_grace_is_an_anomaly_issue_missing(folder: Folder) -> None:
    folder.put(T0, observed(), None)
    view = series(folder.reader(), T0 + timedelta(seconds=_grace() + 1))
    latest = view.latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.PROOF_ABSENT
    assert latest.proof is ObservationProof.ABSENT
    assert _refusal("ISSUE_MISSING") in latest.refusals
    assert latest.read is None
    assert view.latest_proven is None
    assert view.interrupted is True


def test_publishing_keeps_the_last_proven_observation_and_raises_no_interruption(folder: Folder) -> None:
    folder.proven(T0)
    folder.put(T0 + PERIOD, observed(), None)
    view = series(folder.reader(), T0 + PERIOD + timedelta(seconds=30))
    assert view.latest_attempt is not None
    assert view.latest_attempt.status is _status("PUBLISHING")
    assert view.latest_proven is not None
    assert view.latest_proven.started_at == T0
    assert view.interrupted is False
    assert view.freshness is ObservationFreshness.FRESH


def test_loop_stopped_between_the_two_moves_shows_the_anomaly_and_keeps_the_last_proven(folder: Folder) -> None:
    """Arrêt entre le déplacement du rapport et celui de l'issue : le rapport reste seul, à jamais."""
    folder.proven(T0)
    folder.put(T0 + PERIOD, observed(), None)
    view = series(folder.reader(), T0 + 2 * PERIOD)
    assert view.latest_attempt is not None
    assert view.latest_attempt.status is ObservationPassStatus.PROOF_ABSENT
    assert _refusal("ISSUE_MISSING") in view.latest_attempt.refusals
    assert view.interrupted is True
    assert view.latest_proven is not None
    assert view.latest_proven.started_at == T0


def test_report_alone_named_in_the_future_is_never_publishing(folder: Folder) -> None:
    folder.put(T0 + timedelta(minutes=10), observed(), None)
    view = series(folder.reader(), T0)
    latest = view.latest_attempt
    assert latest is not None
    assert latest.status is not _status("PUBLISHING")
    assert latest.status is not ObservationPassStatus.OBSERVED
    assert latest.read is None
    assert view.interrupted is True


def test_publishing_report_carrying_an_amount_is_refused(folder: Folder) -> None:
    folder.put(T0, observed(balance=98765.43), None)
    latest = series(folder.reader(), T0 + timedelta(seconds=10)).latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.REFUSED
    assert ObservationRefusal.REPORT_UNKNOWN_KEY in latest.refusals
    assert "98765" not in latest.model_dump_json()


def test_publishing_report_with_no_checksum_line_yet_stays_publishing(folder: Folder) -> None:
    folder.proven(T0)
    folder.expect([f"{stem(T0)}.json", f"{stem(T0)}.issue.json"])
    folder.put(T0 + PERIOD, observed(), None)
    view = series(folder.reader(sums=True), T0 + PERIOD + timedelta(seconds=30))
    assert view.latest_attempt is not None
    assert view.latest_attempt.status is _status("PUBLISHING")


def test_publishing_report_with_a_differing_checksum_is_refused(folder: Folder) -> None:
    folder.put(T0, observed(), None)
    folder.sums.write_text(f"{'0' * 64} *{stem(T0)}.json\n", encoding="ascii")
    latest = series(folder.reader(sums=True), T0 + timedelta(seconds=30)).latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.REFUSED
    assert ObservationRefusal.CHECKSUM_MISMATCH in latest.refusals


def test_issue_alone_finished_is_refused_report_missing(folder: Folder) -> None:
    folder.put(T0, None, finished(T0))
    latest = series(folder.reader(), T0 + timedelta(minutes=5)).latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.REFUSED
    assert ObservationRefusal.REPORT_MISSING in latest.refusals


def test_issue_alone_from_the_launcher_refusal_is_not_launched(folder: Folder) -> None:
    folder.put(T0, None, launcher_refusal())
    latest = series(folder.reader(), T0 + timedelta(minutes=5)).latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.NOT_LAUNCHED


def test_issue_alone_interrupted_stays_interrupted(folder: Folder) -> None:
    folder.put(T0, None, interrupted(T0))
    view = series(folder.reader(), T0 + timedelta(minutes=5))
    assert view.latest_attempt is not None
    assert view.latest_attempt.status is ObservationPassStatus.INTERRUPTED
    assert view.interrupted is True


# --- E3 : issue au JSON valide mais hors format (cas repris des V22-C2 et V22-C3) ------------------------------------


def _duplicated(document: dict[str, Any], pair: str) -> bytes:
    """Document complet et conforme, dont une clé est écrite deux fois avec la même valeur."""
    return ("{" + pair + ", " + json.dumps(document, ensure_ascii=True)[1:]).encode("ascii")


_NON_CONFORMING_ISSUES: list[tuple[str, Any]] = [
    ("valeur-inconnue", {"issue": "inconnu", "code_sortie": 0}),
    ("liste", [1, 2]),
    ("incomplete", {"issue": "terminé"}),
    ("cle-inconnue", {**finished(T0), "inconnu": 1}),
    ("code-booleen", {**finished(T0), "code_sortie": True}),
    ("delai-texte", {**finished(T0), "delai_s": "120"}),
    ("debut-nombre", {**finished(T0), "debut_utc": 1}),
    ("arretes-booleen", {**interrupted(T0), "processus_arretes": True}),
    ("non-arretes-decimal", {**interrupted(T0), "non_arretes": 0.0}),
]
_NON_CONFORMING_RAW: list[tuple[str, bytes]] = [
    ("cle-en-double", _duplicated(finished(T0), '"code_sortie": 0')),
    ("nan", json.dumps({**finished(T0), "delai_s": float("nan")}).encode("ascii")),
    ("infini", json.dumps({**finished(T0), "delai_s": float("inf")}).encode("ascii")),
    ("moins-infini", json.dumps({**finished(T0), "delai_s": float("-inf")}).encode("ascii")),
]


def _issue_bytes(issue: Any) -> bytes:
    if isinstance(issue, bytes):
        return issue
    return (json.dumps(issue, ensure_ascii=True, indent=2) + "\n").encode("ascii")


_ALL_NON_CONFORMING: list[Any] = [
    pytest.param(_issue_bytes(issue), id=name) for name, issue in _NON_CONFORMING_ISSUES + _NON_CONFORMING_RAW
]


@pytest.mark.parametrize("issue", _ALL_NON_CONFORMING)
def test_non_conforming_issue_with_a_report_is_issue_invalid_never_observed(folder: Folder, issue: bytes) -> None:
    folder.put(T0, observed(), issue)
    view = series(folder.reader(), T0 + timedelta(minutes=5))
    latest = view.latest_attempt
    assert latest is not None
    assert latest.status is not ObservationPassStatus.OBSERVED
    assert latest.status is ObservationPassStatus.REFUSED
    assert latest.proof is ObservationProof.REFUSED
    assert _refusal("ISSUE_INVALID") in latest.refusals
    assert latest.read is None
    assert view.latest_proven is None
    assert view.interrupted is True


@pytest.mark.parametrize("issue", _ALL_NON_CONFORMING)
def test_non_conforming_issue_alone_is_issue_invalid_never_observed(folder: Folder, issue: bytes) -> None:
    folder.put(T0, None, issue)
    view = series(folder.reader(), T0 + timedelta(minutes=5))
    latest = view.latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.REFUSED
    assert _refusal("ISSUE_INVALID") in latest.refusals
    assert latest.read is None
    assert view.latest_proven is None


@pytest.mark.parametrize("issue", _ALL_NON_CONFORMING)
def test_non_conforming_issue_after_a_proven_pass_never_replaces_it(folder: Folder, issue: bytes) -> None:
    folder.proven(T0)
    folder.put(T0 + PERIOD, observed(), issue)
    view = series(folder.reader(), T0 + PERIOD + timedelta(minutes=5))
    assert view.latest_proven is not None
    assert view.latest_proven.started_at == T0
    assert view.latest_attempt is not None
    assert view.latest_attempt.started_at == T0 + PERIOD
    assert _refusal("ISSUE_INVALID") in view.latest_attempt.refusals


def _d11_non_conforming() -> list[Any]:
    """Les mêmes cas pour le lecteur D11 à rapport unique, avec l'heure de son passage d'essai."""
    begun = {"debut_utc": d11._iso7(d11.STARTED), "fin_utc": d11._iso7(d11.ENDED)}
    cases: list[tuple[str, Any]] = [
        ("valeur-inconnue", {"issue": "inconnu", "code_sortie": 0}),
        ("liste", [1, 2]),
        ("incomplete", {"issue": "terminé"}),
        ("cle-inconnue", {**d11.finished(0), "inconnu": 1}),
        ("code-booleen", {**d11.finished(0), "code_sortie": True}),
        ("delai-texte", {**d11.finished(0), "delai_s": "120"}),
        ("debut-nombre", {**d11.finished(0), "debut_utc": 1}),
        ("arretes-booleen", {**d11.interrupted(), **begun, "processus_arretes": True}),
        ("cle-en-double", _duplicated(d11.finished(0), '"code_sortie": 0')),
        ("nan", json.dumps({**d11.finished(0), "delai_s": float("nan")}).encode("ascii")),
        ("infini", json.dumps({**d11.finished(0), "delai_s": float("inf")}).encode("ascii")),
    ]
    return [pytest.param(_issue_bytes(issue), id=name) for name, issue in cases]


@pytest.mark.parametrize("issue", _d11_non_conforming())
def test_d11_non_conforming_issue_with_a_report_is_issue_invalid_never_proven(files: d11.Files, issue: bytes) -> None:
    files.write(d11.observed(), issue)
    response = d11.respond(files.reader())
    assert response.availability is Availability.AVAILABLE
    assert response.proof is ObservationProof.REFUSED
    assert _refusal("ISSUE_INVALID") in response.refusals
    assert response.read is None
    assert response.report_sha256 is not None


@pytest.mark.parametrize("issue", _d11_non_conforming())
def test_d11_non_conforming_issue_without_a_report_is_never_proven(files: d11.Files, issue: bytes) -> None:
    """Sans rapport, le lecteur D11 n'a rien à montrer : indisponible, jamais prouvé (inchangé)."""
    files.write(None, issue)
    response = d11.respond(files.reader())
    assert response.availability is Availability.UNAVAILABLE
    assert response.proof is not ObservationProof.PROVEN
    assert response.read is None


@pytest.mark.parametrize(
    "issue", [None, b'{"issue": "termin', b"\xff\xfe", b""], ids=["absente", "tronquee", "octets", "vide"]
)
def test_absent_or_unreadable_issue_keeps_absent_proof_not_issue_invalid(folder: Folder, issue: bytes | None) -> None:
    """« Preuve absente » reste pour une issue absente ou illisible : JSON invalide ou encodage."""
    folder.put(T0, observed(), issue)
    latest = series(folder.reader(), T0 + timedelta(seconds=_grace() + 1)).latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.PROOF_ABSENT
    assert _refusal("ISSUE_INVALID") not in latest.refusals


# --- E3 : rapport --------------------------------------------------------------------------------------------------

_INVALID_REPORTS: list[Any] = [
    pytest.param(observed(terminal_build=True), id="build-booleen"),
    pytest.param(observed(terminal_build=-1), id="build-negatif"),
    pytest.param(observed(terminal_build="6410"), id="build-texte"),
    pytest.param(observed(terminal_build=6410.0), id="build-decimal"),
    pytest.param(observed(dlls_allowed=1), id="dlls-entier"),
    pytest.param(observed(dlls_allowed="false"), id="dlls-texte"),
    pytest.param(observed(data_origin="XM_INCONNU"), id="provenance-inconnue"),
    pytest.param(refused(attach_error_code=True), id="code-rattachement-booleen"),
    pytest.param(_duplicated(observed(), '"attached": true'), id="cle-en-double"),
    pytest.param(json.dumps(observed(terminal_build=float("nan"))).encode("ascii"), id="nan"),
    pytest.param(json.dumps(observed(terminal_build=float("inf"))).encode("ascii"), id="infini"),
]


@pytest.mark.parametrize("report", _INVALID_REPORTS)
def test_report_of_a_wrong_json_type_is_refused_and_the_value_never_shown(folder: Folder, report: Any) -> None:
    folder.put(T0, report, finished(T0))
    latest = series(folder.reader(), T0 + timedelta(minutes=5)).latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.REFUSED
    assert ObservationRefusal.REPORT_INVALID in latest.refusals
    assert latest.read is None
    assert "XM_INCONNU" not in latest.model_dump_json()


@pytest.mark.parametrize("report", _INVALID_REPORTS)
def test_d11_report_of_a_wrong_json_type_is_refused(files: d11.Files, report: Any) -> None:
    files.write(report, d11.finished(0 if isinstance(report, dict) and report.get("result") == "observé" else 1))
    response = d11.respond(files.reader())
    assert response.proof is ObservationProof.REFUSED
    assert ObservationRefusal.REPORT_INVALID in response.refusals
    assert response.read is None


@pytest.mark.parametrize(("build", "dlls"), [(6410, False), (0, True), (None, None)], ids=["entier", "zero", "nuls"])
def test_report_with_the_expected_types_stays_observed(folder: Folder, build: int | None, dlls: bool | None) -> None:
    folder.put(T0, observed(terminal_build=build, dlls_allowed=dlls), finished(T0))
    latest = series(folder.reader(), T0 + timedelta(minutes=5)).latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.OBSERVED


# --- relecture du chantier 6 : un test par type faux, et l'empreinte pendant la publication --------------------------


def test_issue_with_a_bool_waiting_time_is_issue_invalid(folder: Folder, files: d11.Files) -> None:
    folder.put(T0, observed(), {**finished(T0), "attente_prudentielle_s": True})
    latest = series(folder.reader(), T0 + timedelta(minutes=5)).latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.REFUSED
    assert _refusal("ISSUE_INVALID") in latest.refusals
    assert latest.read is None
    files.write(d11.observed(), {**d11.finished(0), "attente_prudentielle_s": True})
    response = d11.respond(files.reader())
    assert response.proof is ObservationProof.REFUSED
    assert _refusal("ISSUE_INVALID") in response.refusals
    assert response.read is None


def test_report_with_minus_infinity_is_refused(folder: Folder, files: d11.Files) -> None:
    report = json.dumps(observed(terminal_build=float("-inf"))).encode("ascii")
    folder.put(T0, report, finished(T0))
    latest = series(folder.reader(), T0 + timedelta(minutes=5)).latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.REFUSED
    assert ObservationRefusal.REPORT_INVALID in latest.refusals
    assert latest.read is None
    files.write(json.dumps(d11.observed(terminal_build=float("-inf"))).encode("ascii"), d11.finished(0))
    response = d11.respond(files.reader())
    assert response.proof is ObservationProof.REFUSED
    assert ObservationRefusal.REPORT_INVALID in response.refusals
    assert response.read is None


@pytest.mark.parametrize("sums", [None, b"pas une ligne d'empreinte\n"], ids=["fichier-absent", "fichier-illisible"])
def test_publishing_report_with_a_configured_but_unreadable_checksums_file_is_refused(
    folder: Folder, sums: bytes | None
) -> None:
    """Voulu : un fichier d'empreintes configuré mais absent ou illisible refuse tous les passages, celui en
    publication compris ; « publication en cours » n'en exempte aucun."""
    folder.proven(T0)
    if sums is not None:
        folder.sums.write_bytes(sums)
    folder.put(T0 + PERIOD, observed(), None)
    view = series(folder.reader(sums=True), T0 + PERIOD + timedelta(seconds=30))
    assert view.latest_attempt is not None
    assert view.latest_attempt.status is ObservationPassStatus.REFUSED
    assert ObservationRefusal.CHECKSUMS_UNREADABLE in view.latest_attempt.refusals
    assert view.latest_proven is None
    assert view.interrupted is True


# --- E4 : archivage ------------------------------------------------------------------------------------------------


def test_archive_constants_are_pinned() -> None:
    assert observation_series.OBSERVATION_ARCHIVE_DIR == "archives"
    alert: int = observation_series.ARCHIVE_ALERT_ENTRIES
    assert alert == 3000
    assert alert < observation_series.MAX_DIR_ENTRIES == 5000


def test_archive_subfolder_is_ignored_like_in_progress(folder: Folder) -> None:
    folder.proven(T0)
    archives = folder.root / "archives"
    archives.mkdir()
    (archives / f"{stem(T0 - PERIOD)}.json").write_bytes(json.dumps(observed()).encode("ascii"))
    (archives / "manifeste-20261220T100000Z.sha256").write_text("x\n", encoding="ascii")
    view = series(folder.reader(), T0 + timedelta(minutes=5))
    assert view.files_out_of_pattern == 0
    assert view.passes_found == 1
    assert [p.started_at for p in view.history] == [T0]


def test_archive_file_instead_of_a_folder_is_counted_out_of_pattern(folder: Folder) -> None:
    folder.proven(T0)
    (folder.root / "archives").write_text("x", encoding="ascii")
    view = series(folder.reader(), T0 + timedelta(minutes=5))
    assert view.files_out_of_pattern == 1


def test_archive_alert_comes_before_the_limit(folder: Folder, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(observation_series, "ARCHIVE_ALERT_ENTRIES", 4)
    monkeypatch.setattr(observation_series, "MAX_DIR_ENTRIES", 8)
    folder.proven(T0)
    below = series(folder.reader(), T0 + timedelta(minutes=5))
    assert below.archive_due is False
    assert below.final_dir_entries == 2
    folder.proven(T0 + PERIOD)
    due = series(folder.reader(), T0 + PERIOD + timedelta(minutes=5))
    assert due.archive_due is True
    assert due.final_dir_entries == 4


def test_entries_of_the_two_ignored_subfolders_are_not_counted_for_the_alert(
    folder: Folder, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(observation_series, "ARCHIVE_ALERT_ENTRIES", 3)
    folder.proven(T0)
    for sub in ("archives", "en-cours"):
        (folder.root / sub).mkdir()
        for index in range(5):
            (folder.root / sub / f"f{index}.txt").write_text("x", encoding="ascii")
    view = series(folder.reader(), T0 + timedelta(minutes=5))
    assert view.final_dir_entries == 2
    assert view.archive_due is False
