"""Observation périodique du compte de démo A : lecture de plusieurs passages, côté affichage (OBS-CODE, codage seul).

Un dossier final reçoit, par passage, le rapport ``obs-a-AAAAMMJJTHHMMSSZ.json`` et son issue
``obs-a-AAAAMMJJTHHMMSSZ.issue.json``, renommés par la boucle depuis ``en-cours``. L'API les relit sans rien écrire,
sans base, sans MetaTrader5. Ce que les tests prouvent (liste attendue du chantier 5, v3) :

- **chaque passage jugé seul**, par les règles du lecteur D11, plus deux : un nom différent de ``debut_utc`` tronqué à
  la seconde, pour une issue qui le porte, est refusé (C11) ; une heure de fin qui recule n'est jamais « observé »
  (C13) ;
- **issue seule** : « refusé » ou « interrompu » est une tentative non prouvée, sans refus de nommage ; « terminé »
  sans rapport est une anomalie (C31) ; un rapport sans issue reste « preuve absente » (C9) au-delà du délai de
  publication ;
- **dernière observation prouvée** et **dernière tentative** séparées ; une tentative non prouvée en dernier dit
  « interrompue », sans déduire de reprise, et l'observation prouvée antérieure reste affichée avec son âge (C30) ;
- **fraîcheur** contre la période du réglage : au-delà de deux périodes plus 240 s, « en retard », sans cause devinée ;
- **lecture bornée** : ``en-cours`` jamais lu (C10), tout autre nom compté et jamais ouvert (C12), au plus 20 passages ;
- **réglage local** : liste fermée ; aucune clé ne lève la règle D11 pour l'API, et l'API n'ouvre aucun autre fichier
  que ceux du motif et les empreintes (C28) ;
- **aucun montant** : un rapport qui en porte un est refusé, et la valeur n'atteint ni la réponse ni les journaux
  (C29).

Toutes les fixtures sont synthétiques et portent la provenance ``SIMULATED``.
"""

from __future__ import annotations

import builtins
import hashlib
import io
import json
import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.unit.test_api_read import FakeRepository
from traderia.api import observation_series
from traderia.api.accounts import DeclaredAccounts
from traderia.api.app import API_PREFIX, create_app
from traderia.api.observation_report import (
    HISTORICAL_LABEL,
    MAX_FILE_BYTES,
    ObservationReportReader,
    ObservationSettings,
    observation_response,
)
from traderia.api.observation_series import (
    DEFAULT_PERIOD_MINUTES,
    IN_PROGRESS_DIR,
    MAX_PASSES,
    OBSERVATION_PASS_BOUND_SECONDS,
    PUBLICATION_GRACE_SECONDS,
    ObservationSeriesReader,
    ObservationSeriesSettings,
    load_observation_config,
)
from traderia.api.schemas import (
    Availability,
    ChecksumCheck,
    ObservationFreshness,
    ObservationPassStatus,
    ObservationProof,
    ObservationRefusal,
    ObservationResponse,
    ObservationResult,
    ObservationSeriesView,
    ResponseMeta,
)
from traderia.api.views import Assembler
from traderia.config.loading import ConfigError
from traderia.core.ports import FixedClock
from traderia.observability.logging import configure_logging

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 20, 10, 0, 0, tzinfo=UTC)
PERIOD = timedelta(minutes=30)
RUN = timedelta(seconds=29)
CONTROLS = "contrôles 1 à 6 du texte n° 2 satisfaits au rattachement"
SYMBOLS = "non lus : leur relevé demande un second feu vert"
SENTINEL = 98765.43


def observed(**over: Any) -> dict[str, Any]:
    report: dict[str, Any] = {
        "result": "observé",
        "data_origin": "SIMULATED",
        "account": "compte de démo A",
        "controls": CONTROLS,
        "trading_rights": "lecture fictive",
        "authentication": "fictive",
        "account_trade_allowed": False,
        "dlls_allowed": False,
        "terminal_build": 6410,
        "symbols": SYMBOLS,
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
    """Format ``o`` de PowerShell pour un instant UTC : sept décimales, suffixe ``Z``."""
    return at.strftime("%Y-%m-%dT%H:%M:%S.%f") + "0Z"


def finished(start: datetime, code: int | None = 0, *, end: datetime | None = None) -> dict[str, Any]:
    """Issue « terminé » ; ``debut_utc`` porte une fraction de seconde, que le nom tronque."""
    begun = start + timedelta(milliseconds=437)
    return {
        "issue": "terminé",
        "code_sortie": code,
        "debut_utc": _iso7(begun),
        "fin_utc": _iso7(end if end is not None else begun + RUN),
        "delai_s": 120,
        "attente_prudentielle_s": 60,
        "debut_attente_utc": _iso7(begun - timedelta(seconds=61)),
        "fin_attente_utc": _iso7(begun - timedelta(seconds=1)),
    }


def interrupted(start: datetime, *, end: datetime | None = None) -> dict[str, Any]:
    begun = start + timedelta(milliseconds=210)
    return {
        "issue": "interrompu",
        "code_sortie": None,
        "debut_utc": _iso7(begun),
        "fin_utc": _iso7(end if end is not None else begun + timedelta(seconds=120)),
        "delai_s": 120,
        "processus_arretes": 1,
        "non_arretes": 0,
        "lanceur_termine": True,
        "attente_prudentielle_s": 60,
        "debut_attente_utc": _iso7(begun - timedelta(seconds=61)),
        "fin_attente_utc": _iso7(begun - timedelta(seconds=1)),
    }


def launcher_refusal() -> dict[str, Any]:
    """Issue « refusé » : ni ``debut_utc`` ni rapport (constat K2 du lanceur)."""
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
    """Dossier final synthétique, tel que la boucle le laisse après ses renommages."""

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


@pytest.fixture
def folder(tmp_path: Path) -> Folder:
    return Folder(tmp_path)


def meta(now: datetime) -> ResponseMeta:
    return ResponseMeta(generated_at=now, database=Availability.AVAILABLE, environment=None)


def respond(reader: ObservationSeriesReader, now: datetime) -> ObservationResponse:
    return observation_response(meta(now), reader)


def series(reader: ObservationSeriesReader, now: datetime) -> ObservationSeriesView:
    response = respond(reader, now)
    assert response.series is not None
    return response.series


def _ended(at: datetime) -> datetime:
    return at + timedelta(milliseconds=437) + RUN


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Chemins ouverts par le lecteur, par toutes les voies : ``Path.open``, ``Path.read_bytes``, ``builtins.open``,
    ``io.open`` et ``os.open``. Chaque test « jamais ouvert » vérifie aussi que le témoin voit les fichiers admis."""
    paths: list[Path] = []
    original_path_open = Path.open
    original_read = Path.read_bytes
    original_open = builtins.open
    original_os_open = os.open

    def note(file: Any) -> None:
        if isinstance(file, str | bytes | os.PathLike):
            paths.append(Path(os.fsdecode(file)))

    def recording_path_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        note(self)
        return original_path_open(self, *args, **kwargs)

    def recording_read(self: Path) -> bytes:
        note(self)
        return original_read(self)

    def recording_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        note(file)
        return original_open(file, *args, **kwargs)

    def recording_os_open(file: Any, *args: Any, **kwargs: Any) -> int:
        note(file)
        return original_os_open(file, *args, **kwargs)

    monkeypatch.setattr(Path, "open", recording_path_open)
    monkeypatch.setattr(Path, "read_bytes", recording_read)
    monkeypatch.setattr(builtins, "open", recording_open)
    monkeypatch.setattr(io, "open", recording_open)
    monkeypatch.setattr(os, "open", recording_os_open)
    return paths


def _admitted(folder: Folder, at: datetime) -> set[Path]:
    return {folder.root / f"{stem(at)}.json", folder.root / f"{stem(at)}.issue.json"}


# --- réglage local ------------------------------------------------------------------------------------------------


def _config(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "d11.local.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_absent_config_is_not_deployed(tmp_path: Path) -> None:
    assert load_observation_config(tmp_path / "absent.yaml") is None


def test_reading_bounds_are_pinned() -> None:
    assert (MAX_PASSES, OBSERVATION_PASS_BOUND_SECONDS, observation_series.MAX_DIR_ENTRIES) == (20, 240, 5000)


def test_series_config_has_a_thirty_minute_default_period(tmp_path: Path) -> None:
    settings = load_observation_config(_config(tmp_path, "reports_dir: C:/fictif/demo-a\n"))
    assert settings == ObservationSeriesSettings(Path("C:/fictif/demo-a"), DEFAULT_PERIOD_MINUTES, None)
    assert DEFAULT_PERIOD_MINUTES == 30


def test_series_config_with_period_and_checksums(tmp_path: Path) -> None:
    text = "reports_dir: C:/fictif/demo-a\nperiod_minutes: 45\nchecksums_path: C:/fictif/SHA256SUMS.txt\n"
    settings = load_observation_config(_config(tmp_path, text))
    assert settings == ObservationSeriesSettings(Path("C:/fictif/demo-a"), 45, Path("C:/fictif/SHA256SUMS.txt"))


def test_single_report_config_still_selects_the_single_reader(tmp_path: Path) -> None:
    settings = load_observation_config(_config(tmp_path, "report_path: C:/fictif/observation-a.json\n"))
    assert settings == ObservationSettings(Path("C:/fictif/observation-a.json"), None)


@pytest.mark.parametrize(
    "text",
    [
        "reports_dir: ''\n",
        "reports_dir: 12\n",
        "reports_dir: C:/fictif/demo-a\nperiod_minutes: 14\n",
        "reports_dir: C:/fictif/demo-a\nperiod_minutes: 241\n",
        "reports_dir: C:/fictif/demo-a\nperiod_minutes: true\n",
        "reports_dir: C:/fictif/demo-a\nperiod_minutes: '30'\n",
        "reports_dir: C:/fictif/demo-a\nperiod_minutes: 30.0\n",
        "reports_dir: C:/fictif/demo-a\nperiod_minutes: null\n",
        "reports_dir: C:/fictif/demo-a\nchecksums_path: 3\n",
        "reports_dir: C:/fictif/demo-a\nreport_path: C:/fictif/observation-a.json\n",
        "reports_dir: C:/fictif/demo-a\nextra: oui\n",
    ],
)
def test_invalid_series_config_is_refused_without_echoing_the_path(tmp_path: Path, text: str) -> None:
    with pytest.raises(ConfigError) as error:
        load_observation_config(_config(tmp_path, text))
    assert "fictif" not in str(error.value)


@pytest.mark.parametrize(
    "key", ["levee_regle_d11", "d11_lift", "allow_api_during_observation", "api_tolerated", "lever_d11"]
)
@pytest.mark.parametrize("base", ["reports_dir: C:/fictif/demo-a\n", "report_path: C:/fictif/observation-a.json\n"])
def test_no_config_key_can_lift_the_d11_rule(tmp_path: Path, base: str, key: str) -> None:
    """C28 : la levée de la règle D11 ne passe jamais par le réglage de l'API, ni à un rapport ni en série."""
    for value in ("true", "oui", "1"):
        with pytest.raises(ConfigError):
            load_observation_config(_config(tmp_path, f"{base}{key}: {value}\n"))


# --- dossier ------------------------------------------------------------------------------------------------------


def test_empty_folder_means_no_observation_never_zero(folder: Folder) -> None:
    response = respond(folder.reader(), T0)
    assert response.availability is Availability.AVAILABLE
    assert response.label == HISTORICAL_LABEL
    assert response.proof is None
    assert response.read is None
    view = response.series
    assert view is not None
    assert view.freshness is ObservationFreshness.NONE
    assert view.latest_proven is None
    assert view.latest_attempt is None
    assert view.history == ()
    assert view.interrupted is False
    assert view.silence_seconds is None
    assert view.passes_found == 0


def test_missing_folder_is_unavailable_and_names_no_path(tmp_path: Path) -> None:
    reader = ObservationSeriesReader(ObservationSeriesSettings(tmp_path / "absent", 30, None))
    response = respond(reader, T0)
    assert response.availability is Availability.UNAVAILABLE
    assert response.refusals == (ObservationRefusal.REPORTS_DIR_UNREADABLE,)
    assert response.series is None
    assert str(tmp_path) not in response.model_dump_json()


def test_folder_with_too_many_entries_is_refused_unread(
    folder: Folder, monkeypatch: pytest.MonkeyPatch, opened: list[Path]
) -> None:
    monkeypatch.setattr(observation_series, "MAX_DIR_ENTRIES", 4)
    for hour in range(3):
        folder.proven(T0 + timedelta(hours=hour))
    opened.clear()  # seules comptent les ouvertures du lecteur
    response = respond(folder.reader(), T0 + timedelta(hours=3))
    assert response.availability is Availability.UNAVAILABLE
    assert response.refusals == (ObservationRefusal.REPORTS_DIR_TOO_LARGE,)
    assert opened == []


# --- un passage ---------------------------------------------------------------------------------------------------


def test_single_proven_pass_is_both_latest_proven_and_latest_attempt(folder: Folder) -> None:
    folder.proven(T0)
    now = _ended(T0) + timedelta(minutes=5)
    response = respond(folder.reader(), now)
    view = response.series
    assert view is not None
    assert view.latest_attempt == view.latest_proven
    latest = view.latest_proven
    assert latest is not None
    assert latest.status is ObservationPassStatus.OBSERVED
    assert latest.proof is ObservationProof.PROVEN
    assert latest.refusals == ()
    assert latest.started_at == T0
    assert latest.report_file == f"{stem(T0)}.json"
    assert latest.issue_file == f"{stem(T0)}.issue.json"
    assert latest.read is not None
    assert latest.read.result is ObservationResult.OBSERVED
    assert latest.read.observed_at == _ended(T0)
    assert latest.read.age_seconds == 300
    assert latest.read.balance_amount == "non disponible"
    assert view.freshness is ObservationFreshness.FRESH
    assert view.silence_seconds == 300
    assert view.interrupted is False
    assert response.source.data_origin is not None
    assert response.source.data_origin.value == "SIMULATED"


def test_report_without_issue_is_absent_proof_never_observed(folder: Folder) -> None:
    """C9, au-delà du délai de publication compté depuis le début du passage (son nom)."""
    folder.put(T0, observed(), None)
    view = series(folder.reader(), T0 + timedelta(seconds=PUBLICATION_GRACE_SECONDS + 1))
    latest = view.latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.PROOF_ABSENT
    assert latest.proof is ObservationProof.ABSENT
    assert latest.read is None
    assert view.latest_proven is None
    assert view.freshness is ObservationFreshness.NO_PROVEN
    assert view.interrupted is True


def test_launcher_refusal_issue_alone_is_an_attempt_without_naming_refusal(folder: Folder) -> None:
    """C31 : « refusé » n'a ni ``debut_utc`` ni rapport ; son nom n'est pas confronté au contenu."""
    folder.put(T0, None, launcher_refusal())
    latest = series(folder.reader(), T0 + timedelta(minutes=2)).latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.NOT_LAUNCHED
    assert latest.refusals == ()
    assert latest.read is None
    assert latest.issue is not None
    assert latest.issue.outcome == "refusé"


def test_interrupted_issue_alone_is_an_unproven_attempt(folder: Folder) -> None:
    """C31."""
    folder.put(T0, None, interrupted(T0))
    latest = series(folder.reader(), T0 + timedelta(minutes=5)).latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.INTERRUPTED
    assert latest.refusals == ()
    assert latest.read is None


@pytest.mark.parametrize(
    ("partial", "reason"),
    [(b'{"result": "obs', ObservationRefusal.REPORT_NOT_JSON), (b"", ObservationRefusal.REPORT_NOT_JSON)],
)
def test_partial_report_after_an_interruption_stays_interrupted(
    folder: Folder, partial: bytes, reason: ObservationRefusal
) -> None:
    """Un rapport partiel est attendu après une interruption : le passage reste « interrompu », avec un motif."""
    folder.put(T0, partial, interrupted(T0))
    latest = series(folder.reader(), T0 + timedelta(minutes=5)).latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.INTERRUPTED
    assert latest.refusals == (reason,)
    assert latest.read is None


@pytest.mark.parametrize(
    ("report", "reason"),
    [
        (observed(account="compte de démo B"), ObservationRefusal.REPORT_WRONG_ACCOUNT),
        (observed(data_origin="EXTERNAL_HISTORICAL"), ObservationRefusal.REPORT_WRONG_ORIGIN),
        (observed(data_origin="XM_REAL"), ObservationRefusal.REPORT_WRONG_ORIGIN),
    ],
    ids=["autre-compte", "provenance-non-admise", "provenance-reelle"],
)
def test_interrupted_pass_with_a_wrong_account_or_origin_is_refused(
    folder: Folder, report: dict[str, Any], reason: ObservationRefusal
) -> None:
    """Un rapport partiel est attendu après une interruption ; un autre compte ou une autre provenance, non."""
    folder.put(T0, report, interrupted(T0))
    latest = series(folder.reader(), T0 + timedelta(minutes=5)).latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.REFUSED
    assert reason in latest.refusals


def test_interrupted_issue_ending_before_its_start_is_refused(folder: Folder) -> None:
    issue = interrupted(T0)
    issue["fin_utc"] = _iso7(T0 - timedelta(seconds=5))
    folder.put(T0, None, issue)
    latest = series(folder.reader(), T0 + timedelta(minutes=5)).latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.REFUSED
    assert ObservationRefusal.ISSUE_TIMES_INCONSISTENT in latest.refusals


@pytest.mark.parametrize("deviation", ["absent", "different"])
def test_interrupted_pass_files_are_checked_against_the_checksums(folder: Folder, deviation: str) -> None:
    """Avec des empreintes attendues, ce qui est présent d'un passage interrompu y est comparé."""
    folder.put(T0, b'{"result": "obs', interrupted(T0))
    names = [f"{stem(T0)}.json", f"{stem(T0)}.issue.json"]
    folder.expect(names)
    matched = series(folder.reader(sums=True), T0 + timedelta(minutes=5)).latest_attempt
    assert matched is not None
    assert matched.status is ObservationPassStatus.INTERRUPTED
    assert matched.checksums is ChecksumCheck.MATCHED
    if deviation == "absent":
        folder.expect(names[:1])
        reason = ObservationRefusal.CHECKSUM_MISSING
    else:
        (folder.root / names[1]).write_bytes(_bytes(interrupted(T0)) + b" ")
        reason = ObservationRefusal.CHECKSUM_MISMATCH
    latest = series(folder.reader(sums=True), T0 + timedelta(minutes=5)).latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.REFUSED
    assert latest.checksums is ChecksumCheck.REFUSED
    assert reason in latest.refusals


@pytest.mark.parametrize(
    ("report", "reason"),
    [
        (_bytes(observed(attached=False)), ObservationRefusal.REPORT_LEVELS_INCONSISTENT),
        (b" " * (MAX_FILE_BYTES + 1), ObservationRefusal.REPORT_TOO_LARGE),
    ],
    ids=["niveaux-incoherents", "trop-gros"],
)
def test_interrupted_pass_with_a_readable_but_wrong_report_is_refused(
    folder: Folder, report: bytes, reason: ObservationRefusal
) -> None:
    """Seul un rapport partiel (JSON tronqué) est attendu après une interruption ; un rapport lisible mais incohérent,
    ou trop gros pour être partiel, ne l'est pas."""
    folder.put(T0, report, interrupted(T0))
    latest = series(folder.reader(), T0 + timedelta(minutes=5)).latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.REFUSED
    assert reason in latest.refusals


@pytest.mark.parametrize("deviation", ["absent", "different"])
def test_launcher_refusal_issue_is_checked_against_the_checksums(folder: Folder, deviation: str) -> None:
    """Avec des empreintes attendues, l'issue « refusé » du lanceur y est comparée comme tout fichier présent."""
    folder.put(T0, None, launcher_refusal())
    name = f"{stem(T0)}.issue.json"
    folder.expect([name])
    matched = series(folder.reader(sums=True), T0 + timedelta(minutes=2)).latest_attempt
    assert matched is not None
    assert matched.status is ObservationPassStatus.NOT_LAUNCHED
    assert matched.checksums is ChecksumCheck.MATCHED
    if deviation == "absent":
        folder.expect([])
        reason = ObservationRefusal.CHECKSUM_MISSING
    else:
        (folder.root / name).write_bytes(_bytes(launcher_refusal()) + b" ")
        reason = ObservationRefusal.CHECKSUM_MISMATCH
    latest = series(folder.reader(sums=True), T0 + timedelta(minutes=2)).latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.REFUSED
    assert latest.checksums is ChecksumCheck.REFUSED
    assert reason in latest.refusals


def test_finished_issue_without_report_is_an_anomaly_never_observed(folder: Folder) -> None:
    """C31."""
    folder.put(T0, None, finished(T0))
    view = series(folder.reader(), _ended(T0))
    latest = view.latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.REFUSED
    assert latest.refusals == (ObservationRefusal.REPORT_MISSING,)
    assert latest.read is None
    assert view.latest_proven is None


def test_launcher_refusal_issue_with_a_report_is_an_anomaly(folder: Folder) -> None:
    folder.put(T0, observed(), launcher_refusal())
    latest = series(folder.reader(), T0 + timedelta(minutes=2)).latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.REFUSED
    assert ObservationRefusal.ISSUE_NOT_FINISHED in latest.refusals


def test_proven_launcher_refusal_is_proven_but_not_an_observation(folder: Folder) -> None:
    folder.put(T0, refused(), finished(T0, 1))
    view = series(folder.reader(), _ended(T0))
    latest = view.latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.PROVEN_REFUSAL
    assert latest.proof is ObservationProof.PROVEN
    assert view.latest_proven is None
    assert view.interrupted is True


@pytest.mark.parametrize("kind", ["terminé", "interrompu"])
def test_name_different_from_truncated_start_is_refused(folder: Folder, kind: str) -> None:
    """C11 : le nom égale ``debut_utc`` tronqué à la seconde, pour une issue qui le porte."""
    shifted = T0 + timedelta(seconds=60)  # début réel du passage, avant l'attente D4-bis : refusé
    issue = finished(shifted) if kind == "terminé" else interrupted(shifted)
    folder.put(T0, observed(), issue)
    latest = series(folder.reader(), T0 + timedelta(minutes=10)).latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.REFUSED
    assert ObservationRefusal.NAME_START_MISMATCH in latest.refusals
    assert latest.read is None


def test_end_time_going_backwards_is_never_observed(folder: Folder) -> None:
    """C13 : un passage plus récent par son nom, mais fini avant le précédent, est refusé."""
    first, second = T0, T0 + PERIOD
    folder.proven(first)
    folder.put(second, observed(), finished(second, end=_ended(first) - timedelta(seconds=5)))
    view = series(folder.reader(), second + timedelta(minutes=5))
    latest = view.latest_attempt
    assert latest is not None
    assert latest.started_at == second
    assert latest.status is ObservationPassStatus.REFUSED
    assert ObservationRefusal.OUT_OF_ORDER in latest.refusals
    assert view.latest_proven is not None
    assert view.latest_proven.started_at == first


def test_end_time_in_the_future_is_refused_per_pass(folder: Folder) -> None:
    folder.proven(T0)
    now = _ended(T0) - timedelta(seconds=61)
    latest = series(folder.reader(), now).latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.REFUSED
    assert ObservationRefusal.ISSUE_IN_FUTURE in latest.refusals


@pytest.mark.parametrize(
    "issue",
    [b'{"issue": "termin', b"\xff\xfe", b""],
    ids=["tronquee", "octets", "vide"],
)
def test_unreadable_issue_with_a_report_is_absent_proof_never_observed(folder: Folder, issue: bytes) -> None:
    """Règle 7, avec rapport : « preuve absente », comme le lecteur D11."""
    folder.put(T0, observed(), issue)
    view = series(folder.reader(), _ended(T0))
    latest = view.latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.PROOF_ABSENT
    assert latest.read is None
    assert view.latest_proven is None


@pytest.mark.parametrize(
    "issue",
    [b'{"issue": "termin', b"\xff\xfe", b""],
    ids=["tronquee", "octets", "vide"],
)
def test_unreadable_issue_alone_is_refused(folder: Folder, issue: bytes) -> None:
    """Règle 7, sans rapport : refus, jamais une tentative du lanceur ni une observation."""
    folder.put(T0, None, issue)
    latest = series(folder.reader(), _ended(T0)).latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.REFUSED
    assert latest.refusals == (ObservationRefusal.REPORT_MISSING,)


def test_interrupted_pass_ending_before_a_previous_end_is_refused(folder: Folder) -> None:
    folder.proven(T0)
    folder.put(T0 + PERIOD, None, interrupted(T0 + PERIOD, end=_ended(T0) - timedelta(seconds=1)))
    latest = series(folder.reader(), T0 + PERIOD + timedelta(minutes=5)).latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.REFUSED
    assert ObservationRefusal.OUT_OF_ORDER in latest.refusals


def test_a_refused_end_in_the_future_still_counts_for_the_order(folder: Folder) -> None:
    """Un doute gêne la suite : la fin d'un passage refusé compte parmi les fins déjà vues."""
    now = T0 + 3 * PERIOD
    folder.proven(T0)
    folder.put(T0 + PERIOD, observed(), finished(T0 + PERIOD, end=now + timedelta(hours=1)))
    folder.proven(T0 + 2 * PERIOD)
    newest, middle, oldest = series(folder.reader(), now).history
    assert oldest.status is ObservationPassStatus.OBSERVED
    assert ObservationRefusal.ISSUE_IN_FUTURE in middle.refusals
    assert newest.status is ObservationPassStatus.REFUSED
    assert newest.refusals == (ObservationRefusal.OUT_OF_ORDER,)


def test_oversized_file_refuses_only_its_own_pass(folder: Folder) -> None:
    folder.proven(T0)
    folder.put(T0 + PERIOD, b" " * (MAX_FILE_BYTES + 1), finished(T0 + PERIOD))
    folder.proven(T0 + 2 * PERIOD)
    newest, middle, oldest = series(folder.reader(), _ended(T0 + 2 * PERIOD)).history
    assert middle.status is ObservationPassStatus.REFUSED
    assert middle.refusals == (ObservationRefusal.REPORT_TOO_LARGE,)
    assert (newest.status, oldest.status) == (ObservationPassStatus.OBSERVED, ObservationPassStatus.OBSERVED)


def test_symbolic_links_imitating_a_pass_are_counted_never_followed(
    folder: Folder, opened: list[Path], tmp_path: Path
) -> None:
    """Une sortie du dossier est un enjeu de sécurité : un lien au nom d'un passage n'est jamais suivi."""
    outside = tmp_path / "ailleurs"
    outside.mkdir()
    (outside / "rapport.json").write_bytes(_bytes(observed(balance=SENTINEL)))
    (outside / "issue.json").write_bytes(_bytes(finished(T0 + PERIOD)))
    folder.proven(T0)
    links = {
        folder.root / f"{stem(T0 + PERIOD)}.json": outside / "rapport.json",
        folder.root / f"{stem(T0 + PERIOD)}.issue.json": outside / "issue.json",
    }
    try:
        for link, target in links.items():
            link.symlink_to(target)
    except OSError as error:  # Windows sans mode développeur : le job Linux de la CI couvre ce cas
        pytest.skip(f"lien symbolique impossible sur ce poste ({type(error).__name__})")
    opened.clear()  # seules comptent les ouvertures du lecteur
    response = respond(folder.reader(), _ended(T0 + PERIOD))
    assert response.series is not None
    assert [p.started_at for p in response.series.history] == [T0]
    assert response.series.files_out_of_pattern == 2
    assert _admitted(folder, T0) <= set(opened)
    assert not set(opened) & (set(links) | set(links.values()))
    assert "98765" not in response.model_dump_json()


def test_folder_imitating_a_pass_name_is_counted_never_read(folder: Folder, opened: list[Path]) -> None:
    folder.proven(T0)
    imitation = folder.root / f"{stem(T0 + PERIOD)}.json"
    imitation.mkdir()
    (imitation / "rapport.json").write_bytes(_bytes(observed(balance=SENTINEL)))
    opened.clear()  # seules comptent les ouvertures du lecteur
    response = respond(folder.reader(), _ended(T0 + PERIOD))
    assert response.series is not None
    assert [p.started_at for p in response.series.history] == [T0]
    assert response.series.files_out_of_pattern == 1
    assert _admitted(folder, T0) <= set(opened)
    assert not [p for p in opened if imitation in (p, *p.parents)]
    assert "98765" not in response.model_dump_json()


# --- plusieurs passages -------------------------------------------------------------------------------------------


def test_history_is_newest_first_and_each_pass_is_judged_alone(folder: Folder) -> None:
    folder.proven(T0)
    folder.put(T0 + PERIOD, observed(balance=SENTINEL), finished(T0 + PERIOD))
    folder.proven(T0 + 2 * PERIOD)
    view = series(folder.reader(), _ended(T0 + 2 * PERIOD))
    assert [p.started_at for p in view.history] == [T0 + 2 * PERIOD, T0 + PERIOD, T0]
    assert [p.status for p in view.history] == [
        ObservationPassStatus.OBSERVED,
        ObservationPassStatus.REFUSED,
        ObservationPassStatus.OBSERVED,
    ]
    assert view.passes_found == 3
    assert view.interrupted is False


def test_unproven_last_attempt_means_interrupted_and_keeps_the_last_proven_with_its_age(folder: Folder) -> None:
    """C30 : aucune reprise n'est déduite d'un fichier plus ancien."""
    folder.proven(T0)
    folder.put(T0 + PERIOD, None, interrupted(T0 + PERIOD))
    now = T0 + PERIOD + timedelta(minutes=10)
    view = series(folder.reader(), now)
    assert view.interrupted is True
    assert view.latest_attempt is not None
    assert view.latest_attempt.status is ObservationPassStatus.INTERRUPTED
    assert view.latest_proven is not None
    assert view.latest_proven.started_at == T0
    assert view.latest_proven.read is not None
    assert view.latest_proven.read.age_seconds == int((now - _ended(T0)).total_seconds())
    assert view.silence_seconds == int((now - _ended(T0)).total_seconds())


def test_attempts_without_any_proven_observation(folder: Folder) -> None:
    folder.put(T0, None, launcher_refusal())
    folder.put(T0 + PERIOD, None, launcher_refusal())
    view = series(folder.reader(), T0 + PERIOD + timedelta(minutes=1))
    assert view.freshness is ObservationFreshness.NO_PROVEN
    assert view.latest_proven is None
    assert view.silence_seconds is None
    assert view.interrupted is True


@pytest.mark.parametrize("period_minutes", [15, 30, 240])
def test_late_after_two_periods_and_one_pass_duration(folder: Folder, period_minutes: int) -> None:
    folder.proven(T0)
    limit = 2 * period_minutes * 60 + OBSERVATION_PASS_BOUND_SECONDS
    reader = folder.reader(period_minutes=period_minutes)
    on_time = series(reader, _ended(T0) + timedelta(seconds=limit))
    assert on_time.freshness is ObservationFreshness.FRESH
    assert on_time.late_after_seconds == limit
    assert on_time.period_minutes == period_minutes
    late = series(reader, _ended(T0) + timedelta(seconds=limit + 1))
    assert late.freshness is ObservationFreshness.LATE
    assert late.latest_proven is not None  # le retard n'efface jamais la dernière observation prouvée
    assert late.silence_seconds == limit + 1


def test_only_the_newest_passes_are_read(folder: Folder, opened: list[Path]) -> None:
    count = MAX_PASSES + 3
    for index in range(count):
        folder.proven(T0 + index * PERIOD)
    last = T0 + (count - 1) * PERIOD
    opened.clear()  # seules comptent les ouvertures du lecteur
    view = series(folder.reader(), _ended(last))
    assert len(view.history) == MAX_PASSES == view.max_passes
    assert view.passes_found == count
    assert view.passes_not_read == 3
    assert view.history[-1].started_at == T0 + 3 * PERIOD
    assert _admitted(folder, last) <= set(opened)  # le témoin voit les fichiers admis
    oldest = {f"{stem(T0 + i * PERIOD)}.json" for i in range(3)} | {
        f"{stem(T0 + i * PERIOD)}.issue.json" for i in range(3)
    }
    assert not {p.name for p in opened} & oldest


def test_in_progress_folder_is_never_read_nor_counted(folder: Folder, opened: list[Path]) -> None:
    """C10 : la boucle y fait écrire le lanceur ; un passage n'existe qu'après ses renommages."""
    assert IN_PROGRESS_DIR == "en-cours"
    folder.proven(T0)
    pending = folder.root / IN_PROGRESS_DIR
    pending.mkdir()
    later = T0 + PERIOD
    (pending / f"{stem(later)}.json").write_bytes(_bytes(observed()))
    (pending / f"{stem(later)}.issue.json").write_bytes(_bytes(finished(later)))
    opened.clear()  # seules comptent les ouvertures du lecteur
    view = series(folder.reader(), _ended(later))
    assert [p.started_at for p in view.history] == [T0]
    assert view.files_out_of_pattern == 0
    assert _admitted(folder, T0) <= set(opened)
    assert not [p for p in opened if pending in p.parents]


def test_names_out_of_the_exact_pattern_are_counted_never_opened(folder: Folder, opened: list[Path]) -> None:
    """C12."""
    folder.proven(T0)
    strays = [
        "obs-a-2026122T100000Z.json",
        "OBS-A-20261220T103000Z.json",
        "obs-b-20261220T103000Z.json",
        "obs-a-20261220T103000Z.json.bak",
        "notes.txt",
    ]
    for name in strays:
        (folder.root / name).write_bytes(_bytes(observed()))
    (folder.root / "autre").mkdir()
    opened.clear()  # seules comptent les ouvertures du lecteur
    view = series(folder.reader(), _ended(T0))
    assert view.files_out_of_pattern == len(strays) + 1
    assert [p.started_at for p in view.history] == [T0]
    assert _admitted(folder, T0) <= set(opened)
    assert not {p.name for p in opened} & set(strays)


@pytest.mark.parametrize(
    "name",
    [
        "obs-a-12345678T000000Z.json",
        "obs-a-20261320T000000Z.json",
        "obs-a-20261220T250000Z.issue.json",
        "obs-a-20261232T000000Z.json",
    ],
)
def test_name_with_an_invalid_timestamp_is_counted_never_opened_nor_shown(
    folder: Folder, opened: list[Path], name: str
) -> None:
    """Le motif laisse passer quatorze chiffres quelconques : seul un horodatage valide fait un passage, et seul un
    passage montre son nom, sans masque."""
    folder.proven(T0)
    stray = folder.root / name
    stray.write_bytes(_bytes(observed()))
    opened.clear()  # seules comptent les ouvertures du lecteur
    response = respond(folder.reader(), _ended(T0))
    assert response.series is not None
    assert [p.started_at for p in response.series.history] == [T0]
    assert response.series.files_out_of_pattern == 1
    assert _admitted(folder, T0) <= set(opened)
    assert stray not in opened
    text = response.model_dump_json()
    assert name not in text
    assert "12345678" not in text


def test_launcher_error_output_is_ignored_unread_and_uncounted(folder: Folder, opened: list[Path]) -> None:
    """Sortie d'erreur du lanceur (``<passage>.stderr.txt``) : ni lue, ni comptée hors motif."""
    folder.proven(T0)
    error_output = folder.root / f"{stem(T0)}.stderr.txt"
    error_output.write_text("journal filtré fictif\n", encoding="utf-8")
    opened.clear()  # seules comptent les ouvertures du lecteur
    view = series(folder.reader(), _ended(T0))
    assert view.files_out_of_pattern == 0
    assert _admitted(folder, T0) <= set(opened)
    assert error_output not in opened


def test_reader_opens_only_matching_passes_and_the_checksums(
    folder: Folder, opened: list[Path], tmp_path: Path
) -> None:
    """C28 : un réglage de la boucle, où qu'il soit, n'est jamais lu par l'API."""
    folder.proven(T0)
    folder.expect([f"{stem(T0)}.json", f"{stem(T0)}.issue.json"])
    for place in (folder.root, tmp_path):
        (place / "observation-boucle.local.yaml").write_text("levee_regle_d11: true\n", encoding="utf-8")
    opened.clear()  # seules comptent les ouvertures du lecteur
    respond(folder.reader(sums=True), _ended(T0))
    allowed = {folder.root / f"{stem(T0)}.json", folder.root / f"{stem(T0)}.issue.json", folder.sums}
    assert opened
    assert set(opened) <= allowed


# --- empreintes ---------------------------------------------------------------------------------------------------


def test_checksums_are_matched_per_pass_by_exact_name(folder: Folder) -> None:
    folder.proven(T0)
    folder.proven(T0 + PERIOD)
    folder.expect([f"{stem(T0)}.json", f"{stem(T0)}.issue.json"])  # le second passage n'y est pas
    view = series(folder.reader(sums=True), _ended(T0 + PERIOD))
    newest, oldest = view.history
    assert oldest.status is ObservationPassStatus.OBSERVED
    assert oldest.checksums is ChecksumCheck.MATCHED
    assert newest.status is ObservationPassStatus.REFUSED
    assert newest.refusals == (ObservationRefusal.CHECKSUM_MISSING,)


# --- aucun montant ------------------------------------------------------------------------------------------------


def _numbers(value: Any, path: str = "") -> Iterator[tuple[str, Any]]:
    if isinstance(value, bool):
        return
    if isinstance(value, int | float):
        yield path, value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _numbers(item, f"{path}.{key}")
    elif isinstance(value, list):
        for item in value:
            yield from _numbers(item, f"{path}[]")


@pytest.mark.parametrize("key", ["balance", "equity", "margin", "profit"])
def test_report_carrying_an_amount_is_refused_and_the_value_never_shown(folder: Folder, key: str) -> None:
    """C29 : en multi-passages, le passage refusé est une tentative, jamais une observation."""
    folder.proven(T0)
    folder.put(T0 + PERIOD, observed(**{key: SENTINEL}), finished(T0 + PERIOD))
    response = respond(folder.reader(), _ended(T0 + PERIOD))
    view = response.series
    assert view is not None
    assert view.latest_attempt is not None
    assert view.latest_attempt.status is ObservationPassStatus.REFUSED
    assert view.latest_attempt.refusals == (ObservationRefusal.REPORT_UNKNOWN_KEY,)
    assert view.latest_proven is not None
    assert view.latest_proven.started_at == T0
    text = response.model_dump_json()
    assert "98765" not in text
    assert f'"{key}"' not in text


def test_interrupted_report_carrying_an_amount_is_refused(folder: Folder) -> None:
    folder.put(T0, observed(balance=SENTINEL), interrupted(T0))
    response = respond(folder.reader(), T0 + timedelta(minutes=5))
    assert response.series is not None
    latest = response.series.latest_attempt
    assert latest is not None
    assert latest.status is ObservationPassStatus.REFUSED
    assert ObservationRefusal.REPORT_UNKNOWN_KEY in latest.refusals
    assert "98765" not in response.model_dump_json()


def test_only_exit_codes_ages_counters_and_period_are_numbers(folder: Folder) -> None:
    folder.proven(T0)
    folder.put(T0 + PERIOD, refused(attach_error_code=-10005), finished(T0 + PERIOD, 1))
    body = json.loads(respond(folder.reader(), _ended(T0 + PERIOD)).model_dump_json())
    allowed = {
        "exit_code",
        "age_seconds",
        "period_minutes",
        "max_passes",
        "passes_found",
        "passes_not_read",
        "files_out_of_pattern",
        "final_dir_entries",
        "silence_seconds",
        "late_after_seconds",
    }
    for path, _ in _numbers(body):
        assert path.rsplit(".", 1)[-1] in allowed, path
    assert -10005 not in [value for _, value in _numbers(body)]
    assert 6410 not in [value for _, value in _numbers(body)]


# --- journaux, écriture, route ------------------------------------------------------------------------------------


def test_logs_carry_codes_and_counters_only(folder: Folder) -> None:
    stream = io.StringIO()
    configure_logging(stream=stream, service="test-observation", level="DEBUG")
    folder.proven(T0)
    folder.put(T0 + PERIOD, observed(balance=SENTINEL), finished(T0 + PERIOD))
    respond(folder.reader(), _ended(T0 + PERIOD))
    text = stream.getvalue()
    assert "REPORT_UNKNOWN_KEY" in text
    for word in (str(folder.root), "demo-a", stem(T0), "98765"):
        assert word not in text, word


def test_reader_writes_nothing(folder: Folder) -> None:
    folder.proven(T0)
    folder.put(T0 + PERIOD, None, launcher_refusal())
    before = sorted((p.name, p.stat().st_mtime_ns) for p in folder.root.iterdir())
    respond(folder.reader(), _ended(T0 + PERIOD))
    assert sorted((p.name, p.stat().st_mtime_ns) for p in folder.root.iterdir()) == before


def test_single_report_reader_carries_no_series(tmp_path: Path) -> None:
    report = tmp_path / "observation-a.json"
    response = observation_response(meta(T0), ObservationReportReader(ObservationSettings(report, None)))
    assert response.series is None


def _client(reader: ObservationSeriesReader) -> TestClient:
    assembler = Assembler(
        FakeRepository(),
        FixedClock(_ended(T0) + timedelta(minutes=1)),
        lambda: DeclaredAccounts(Availability.NOT_DEPLOYED),
        observation=reader,
    )
    return TestClient(create_app(assembler), base_url="http://127.0.0.1:8765", raise_server_exceptions=False)


def test_route_serves_the_series_read_only(folder: Folder) -> None:
    folder.proven(T0)
    response = _client(folder.reader()).get(f"{API_PREFIX}/observation")
    assert response.status_code == 200
    body = response.json()
    assert body["meta"]["read_only"] is True
    assert body["label"] == HISTORICAL_LABEL
    assert body["series"]["freshness"] == "FRESH"
    assert body["series"]["latest_proven"]["read"]["balance_amount"] == "non disponible"
    ObservationResponse.model_validate(body)
    assert _client(folder.reader()).post(f"{API_PREFIX}/observation").status_code == 405
