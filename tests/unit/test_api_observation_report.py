"""Rapport d'observation du compte de démo A (D11), raccordé à l'interface en lecture seule (RACCORD-A).

Deux fichiers lus hors du dépôt, jamais écrits : le rapport JSON du lanceur et son issue (``<rapport>.issue.json``),
désignés par un réglage local non versionné. Ce que les tests prouvent :

- **preuve d'exécution** : le rapport n'est montré qu'associé à une issue « terminé » dont le code de sortie
  correspond au résultat ; issue absente ou illisible : « preuve absente », aucun niveau ; incohérence ou empreinte
  attendue différente : refus, jamais « observé » ;
- **empreintes** : SHA-256 des octets lus (les mêmes que ceux qui sont analysés) ; empreintes attendues au format
  ``sha256sum``, rapprochées par nom de fichier exact ; un nom en double est refusé ;
- **horodatage réel** : l'heure de fin de l'issue, ni l'heure du fichier ni celle de l'affichage ; l'âge se compte
  depuis elle ;
- **libellé permanent** : « observation historique, pas une connexion active » ;
- **quatre niveaux distincts** (JSON valide, attaché, compte contrôlé, solde validé) ; « lecture complète » seulement
  avec « observé » et les trois booléens vrais ;
- **solde** : « lecture du solde validée » distincte de « montant : non disponible » ; aucun champ numérique venu du
  rapport hors code de sortie et âge ; une clé inconnue (``balance``, ``equity``…) refuse le rapport ;
- **confidentialité** : aucun chemin, aucun numéro, aucun build ni code d'erreur du terminal dans la réponse ou les
  journaux.

Toutes les fixtures sont synthétiques et portent la provenance ``SIMULATED`` ; les fichiers réels de D11 ne sont ni lus
ni copiés par les tests.
"""

from __future__ import annotations

import hashlib
import io
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.unit.test_api_read import FakeRepository
from traderia.api.accounts import DeclaredAccounts
from traderia.api.app import API_PREFIX, create_app
from traderia.api.observation_report import (
    ACCOUNT_A_LABEL,
    ALLOWED_REPORT_ORIGINS,
    AMOUNT_NOT_AVAILABLE,
    DEFAULT_OBSERVATION_SETTINGS_PATH,
    HISTORICAL_LABEL,
    MAX_FILE_BYTES,
    ObservationReportReader,
    ObservationSettings,
    issue_path_for,
    load_observation_settings,
    observation_response,
)
from traderia.api.schemas import (
    Availability,
    ChecksumCheck,
    ObservationLevel,
    ObservationProof,
    ObservationRefusal,
    ObservationResponse,
    ObservationResult,
    ResponseMeta,
)
from traderia.api.views import Assembler
from traderia.config.loading import ConfigError
from traderia.core.contracts.enums import DataOrigin
from traderia.core.ports import FixedClock
from traderia.observability.logging import configure_logging

pytestmark = pytest.mark.unit

STARTED = datetime(2026, 12, 19, 21, 0, 12, tzinfo=UTC)
ENDED = datetime(2026, 12, 19, 21, 0, 41, tzinfo=UTC)
NOW = ENDED + timedelta(hours=7, minutes=59, seconds=19)
REPORT_NAME = "2026-12-19-essai-observation-a.json"
ISSUE_NAME = "2026-12-19-essai-observation-a.issue.json"
CONTROLS = "contrôles 1 à 6 du texte n° 2 satisfaits au rattachement"
SYMBOLS = "non lus : leur relevé demande un second feu vert"
BUILD = 6410
ATTACH_ERROR = -10005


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
        "terminal_build": BUILD,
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


def finished(code: int | None = 0, **over: Any) -> dict[str, Any]:
    issue: dict[str, Any] = {
        "issue": "terminé",
        "code_sortie": code,
        "debut_utc": _iso7(STARTED),
        "fin_utc": _iso7(ENDED),
        "delai_s": 120,
        "attente_prudentielle_s": 60,
        "debut_attente_utc": _iso7(STARTED - timedelta(seconds=61)),
        "fin_attente_utc": _iso7(STARTED - timedelta(seconds=1)),
    }
    issue.update(over)
    return issue


def interrupted() -> dict[str, Any]:
    return {
        "issue": "interrompu",
        "code_sortie": None,
        "debut_utc": _iso7(STARTED),
        "fin_utc": _iso7(ENDED),
        "delai_s": 120,
        "processus_arretes": 1,
        "non_arretes": 0,
        "lanceur_termine": True,
        "attente_prudentielle_s": 60,
        "debut_attente_utc": _iso7(STARTED - timedelta(seconds=61)),
        "fin_attente_utc": _iso7(STARTED - timedelta(seconds=1)),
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


def _bytes(content: dict[str, Any] | str | bytes) -> bytes:
    if isinstance(content, bytes):
        return content
    if isinstance(content, str):
        return content.encode("utf-8")
    return (json.dumps(content, ensure_ascii=True, indent=2) + "\n").encode("ascii")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


class Files:
    """Rapport, issue et empreintes attendues écrits dans un répertoire temporaire, comme le lanceur les laisse."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.report = root / REPORT_NAME
        self.issue = root / ISSUE_NAME
        self.sums = root / "SHA256SUMS.txt"

    def write(
        self,
        report: dict[str, Any] | str | bytes | None = None,
        issue: dict[str, Any] | str | bytes | None = None,
    ) -> tuple[bytes | None, bytes | None]:
        raw_report = None if report is None else _bytes(report)
        raw_issue = None if issue is None else _bytes(issue)
        if raw_report is not None:
            self.report.write_bytes(raw_report)
        if raw_issue is not None:
            self.issue.write_bytes(raw_issue)
        return raw_report, raw_issue

    def expect(self, lines: list[str]) -> None:
        self.sums.write_text("".join(f"{line}\n" for line in lines), encoding="ascii")

    def reader(self, *, sums: bool = False) -> ObservationReportReader:
        return ObservationReportReader(ObservationSettings(self.report, self.sums if sums else None))


@pytest.fixture
def files(tmp_path: Path) -> Files:
    return Files(tmp_path)


META = ResponseMeta(generated_at=NOW, database=Availability.AVAILABLE, environment=None)


def respond(reader: ObservationReportReader | None) -> ObservationResponse:
    return observation_response(META, reader)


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


# --- réglage local ------------------------------------------------------------------------------------------------


def test_absent_setting_means_not_deployed(tmp_path: Path) -> None:
    assert load_observation_settings(tmp_path / "absent.yaml") is None
    response = respond(None)
    assert response.availability is Availability.NOT_DEPLOYED
    assert response.proof is None
    assert response.read is None
    assert response.label == HISTORICAL_LABEL


def test_default_setting_is_local_and_ignored_by_git() -> None:
    assert Path("config/ui/d11.local.yaml") == DEFAULT_OBSERVATION_SETTINGS_PATH
    root = Path(__file__).resolve().parents[2]
    ignored = (root / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "config/ui/d11.local.yaml" in ignored


def test_versioned_example_holds_only_fictitious_paths() -> None:
    root = Path(__file__).resolve().parents[2]
    example = root / "config" / "ui" / "d11.example.yaml"
    text = example.read_text(encoding="utf-8")
    for word in ("Administrateur", "USERPROFILE", "TraderIA-Supervision", "06-", "TraderIA-Diagnostic", "Users"):
        assert word not in text, word
    settings = load_observation_settings(example)
    assert settings is not None
    assert settings.report_path.name.endswith(".json")


def test_valid_setting_with_and_without_checksums(tmp_path: Path) -> None:
    path = tmp_path / "d11.local.yaml"
    path.write_text("report_path: C:/fictif/observation-a.json\n", encoding="utf-8")
    settings = load_observation_settings(path)
    assert settings == ObservationSettings(Path("C:/fictif/observation-a.json"), None)
    path.write_text(
        "report_path: C:/fictif/observation-a.json\nchecksums_path: C:/fictif/SHA256SUMS.txt\n", encoding="utf-8"
    )
    settings = load_observation_settings(path)
    assert settings is not None
    assert settings.checksums_path == Path("C:/fictif/SHA256SUMS.txt")


@pytest.mark.parametrize(
    "text",
    [
        "checksums_path: C:/fictif/SHA256SUMS.txt\n",
        "report_path: C:/fictif/observation-a.txt\n",
        "report_path: C:/fictif/observation-a.issue.json\n",
        "report_path: 12\n",
        "report_path: C:/fictif/observation-a.json\nchecksums_path: 3\n",
        "report_path: C:/fictif/observation-a.json\nextra: oui\n",
        "report_path: ''\n",
    ],
)
def test_invalid_setting_refuses_and_never_echoes_the_path(tmp_path: Path, text: str) -> None:
    path = tmp_path / "d11.local.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError) as caught:
        load_observation_settings(path)
    assert "fictif" not in str(caught.value)


def test_issue_path_follows_the_launcher_rule() -> None:
    assert issue_path_for(Path("C:/fictif/observation-a.json")) == Path("C:/fictif/observation-a.issue.json")


# --- preuve d'exécution ------------------------------------------------------------------------------------------


def test_complete_observation_is_proven_with_its_real_time_and_age(files: Files) -> None:
    raw_report, raw_issue = files.write(observed(), finished(0))
    assert raw_report is not None and raw_issue is not None
    response = respond(files.reader())
    assert response.availability is Availability.AVAILABLE
    assert response.proof is ObservationProof.PROVEN
    assert response.refusals == ()
    assert response.label == HISTORICAL_LABEL
    assert response.source.data_origin is DataOrigin.SIMULATED
    assert response.report_file == REPORT_NAME
    assert response.issue_file == ISSUE_NAME
    assert response.report_sha256 == _sha(raw_report)
    assert response.issue_sha256 == _sha(raw_issue)
    assert response.checksums is ChecksumCheck.NOT_PROVIDED
    issue = response.issue
    assert issue is not None
    assert (issue.outcome, issue.exit_code) == ("terminé", 0)
    assert issue.started_at == STARTED
    assert issue.ended_at == ENDED
    read = response.read
    assert read is not None
    assert read.result is ObservationResult.OBSERVED
    assert read.account == ACCOUNT_A_LABEL
    assert read.level is ObservationLevel.BALANCE_READ
    assert read.complete is True
    assert (read.attached, read.account_checked, read.balance_read) == (True, True, True)
    assert read.balance_amount == AMOUNT_NOT_AVAILABLE
    assert read.observed_at == ENDED
    assert read.age_seconds == int((NOW - ENDED).total_seconds())


def test_observed_time_is_never_the_file_time(files: Files) -> None:
    files.write(observed(), finished(0))
    response = respond(files.reader())
    assert response.read is not None
    assert response.read.observed_at == ENDED  # l'heure de fin de l'issue, pas celle de l'écriture du fichier


def test_balance_read_false_is_a_partial_read_at_account_checked(files: Files) -> None:
    files.write(observed(balance_read=False), finished(0))
    read = respond(files.reader()).read
    assert read is not None
    assert read.level is ObservationLevel.ACCOUNT_CHECKED
    assert read.complete is False
    assert read.balance_read is False
    assert read.balance_amount == AMOUNT_NOT_AVAILABLE


def test_proven_launcher_refusal_shows_its_level_and_codes(files: Files) -> None:
    files.write(refused(), finished(1))
    response = respond(files.reader())
    assert response.proof is ObservationProof.PROVEN
    read = response.read
    assert read is not None
    assert read.result is ObservationResult.LAUNCHER_REFUSAL
    assert read.level is ObservationLevel.ATTACHED
    assert read.complete is False
    assert read.launcher_tier == "terminal"
    assert read.launcher_reasons == ("TERMINAL_DISCONNECTED",)
    assert read.account is None


def test_launcher_refusal_before_attaching_stays_at_valid_json(files: Files) -> None:
    files.write(refused(attached=False, palier=None, reasons=["CONFIGURATION_REFUSED"]), finished(1))
    read = respond(files.reader()).read
    assert read is not None
    assert read.level is ObservationLevel.VALID_JSON
    assert read.launcher_tier is None


@pytest.mark.parametrize(
    "issue",
    [None, "pas du json", b"\xff\xfe", [1, 2], {"issue": "terminé"}, {**finished(0), "inconnu": 1}],
    ids=["absente", "texte", "octets", "liste", "incomplete", "cle-inconnue"],
)
def test_missing_or_unreadable_issue_is_absent_proof_with_no_level(files: Files, issue: Any) -> None:
    raw_issue = issue if isinstance(issue, dict | str | bytes) or issue is None else json.dumps(issue)
    files.write(observed(), raw_issue)
    response = respond(files.reader())
    assert response.availability is Availability.AVAILABLE
    assert response.proof is ObservationProof.ABSENT
    assert response.read is None
    assert response.issue is None
    assert response.report_sha256 is not None  # l'empreinte du rapport reste affichée


@pytest.mark.parametrize(
    ("report", "issue", "reason"),
    [
        (observed(), finished(1), ObservationRefusal.EXIT_CODE_MISMATCH),
        (refused(), finished(0), ObservationRefusal.EXIT_CODE_MISMATCH),
        (observed(), finished(2), ObservationRefusal.EXIT_CODE_MISMATCH),
        (observed(), interrupted(), ObservationRefusal.ISSUE_NOT_FINISHED),
        (observed(), launcher_refusal(), ObservationRefusal.ISSUE_NOT_FINISHED),
        (
            observed(),
            finished(0, debut_utc=_iso7(ENDED), fin_utc=_iso7(STARTED)),
            ObservationRefusal.ISSUE_TIMES_INCONSISTENT,
        ),
        (
            observed(),
            finished(0, fin_utc=_iso7(NOW + timedelta(minutes=5))),
            ObservationRefusal.ISSUE_IN_FUTURE,
        ),
    ],
    ids=["observe-code-1", "refus-code-0", "code-2", "interrompu", "refuse", "heures-inversees", "futur"],
)
def test_inconsistent_issue_is_a_refusal_never_observed(
    files: Files, report: dict[str, Any], issue: dict[str, Any], reason: ObservationRefusal
) -> None:
    files.write(report, issue)
    response = respond(files.reader())
    assert response.proof is ObservationProof.REFUSED
    assert reason in response.refusals
    assert response.read is None


# --- rapport -------------------------------------------------------------------------------------------------------


def test_missing_report_is_unavailable(files: Files) -> None:
    files.write(None, finished(0))
    response = respond(files.reader())
    assert response.availability is Availability.UNAVAILABLE
    assert response.refusals == (ObservationRefusal.REPORT_MISSING,)
    assert response.proof is None
    assert response.read is None
    assert response.report_sha256 is None


def test_oversized_report_is_refused_unread(files: Files) -> None:
    files.write(b" " * (MAX_FILE_BYTES + 1), finished(0))
    response = respond(files.reader())
    assert response.availability is Availability.UNAVAILABLE
    assert response.refusals == (ObservationRefusal.REPORT_TOO_LARGE,)
    assert response.report_sha256 is None


@pytest.mark.parametrize(
    ("report", "reason"),
    [
        ("pas du json", ObservationRefusal.REPORT_NOT_JSON),
        (b"\xff\xfe\x00", ObservationRefusal.REPORT_NOT_JSON),
        ("[1, 2]", ObservationRefusal.REPORT_INVALID),
        (observed(balance="100.00"), ObservationRefusal.REPORT_UNKNOWN_KEY),
        (observed(balance=123.45), ObservationRefusal.REPORT_UNKNOWN_KEY),
        (observed(equity=99.5), ObservationRefusal.REPORT_UNKNOWN_KEY),
        (observed(login=12345678), ObservationRefusal.REPORT_UNKNOWN_KEY),
        (observed(server="Fictif-Demo"), ObservationRefusal.REPORT_UNKNOWN_KEY),
        (refused(balance=1.0), ObservationRefusal.REPORT_UNKNOWN_KEY),
        (observed(result="connecté"), ObservationRefusal.REPORT_INVALID),
        (observed(attached="oui"), ObservationRefusal.REPORT_INVALID),
        (observed(controls="autre texte"), ObservationRefusal.REPORT_INVALID),
        (observed(account="compte de démo B"), ObservationRefusal.REPORT_WRONG_ACCOUNT),
        (observed(data_origin="XM_REAL"), ObservationRefusal.REPORT_WRONG_ORIGIN),
        (observed(data_origin="EXTERNAL_HISTORICAL"), ObservationRefusal.REPORT_WRONG_ORIGIN),
        (observed(data_origin=None), ObservationRefusal.REPORT_WRONG_ORIGIN),
        (observed(account_checked=False), ObservationRefusal.REPORT_LEVELS_INCONSISTENT),
        (observed(attached=False), ObservationRefusal.REPORT_LEVELS_INCONSISTENT),
        (refused(attached=False, account_checked=True), ObservationRefusal.REPORT_LEVELS_INCONSISTENT),
        (refused(account_checked=False, balance_read=True), ObservationRefusal.REPORT_LEVELS_INCONSISTENT),
        (refused(reasons=[]), ObservationRefusal.REPORT_INVALID),
        (refused(reasons=["texte libre"]), ObservationRefusal.REPORT_INVALID),
        (refused(palier="ailleurs"), ObservationRefusal.REPORT_INVALID),
    ],
)
def test_report_outside_the_closed_format_is_refused(files: Files, report: Any, reason: ObservationRefusal) -> None:
    files.write(report, finished(0 if isinstance(report, dict) and report.get("result") == "observé" else 1))
    response = respond(files.reader())
    assert response.availability is Availability.AVAILABLE
    assert response.proof is ObservationProof.REFUSED
    assert reason in response.refusals
    assert response.read is None
    assert response.report_sha256 is not None


def test_unknown_amount_key_never_reaches_the_response(files: Files) -> None:
    files.write(observed(balance=123.45, equity=678.9), finished(0))
    text = respond(files.reader()).model_dump_json()
    assert "123.45" not in text
    assert "678.9" not in text
    assert 'balance"' not in text.replace("balance_read", "").replace("balance_amount", "")


def test_report_with_utf8_bom_is_read(files: Files) -> None:
    files.write(b"\xef\xbb\xbf" + _bytes(observed()), finished(0))
    assert respond(files.reader()).proof is ObservationProof.PROVEN


def test_fictitious_xm_demo_report_is_read_and_keeps_its_origin(files: Files) -> None:
    """Le vrai rapport D11 porte XM_DEMO (paquet officiel) : il est admis. Rapport, issue et empreintes sont fictifs
    ici, jamais présentés comme une mesure."""
    raw_report, raw_issue = files.write(observed(data_origin=DataOrigin.XM_DEMO.value), finished(0))
    assert raw_report is not None and raw_issue is not None
    files.expect([f"{_sha(raw_report)} *{REPORT_NAME}", f"{_sha(raw_issue)} *{ISSUE_NAME}"])
    response = respond(files.reader(sums=True))
    assert response.proof is ObservationProof.PROVEN
    assert response.checksums is ChecksumCheck.MATCHED
    assert response.source.data_origin is DataOrigin.XM_DEMO
    assert response.read is not None
    assert response.read.complete is True
    assert response.read.balance_amount == AMOUNT_NOT_AVAILABLE


@pytest.mark.parametrize("origin", [DataOrigin.XM_REAL, DataOrigin.EXTERNAL_HISTORICAL])
def test_real_or_external_report_is_refused_and_its_origin_never_shown(files: Files, origin: DataOrigin) -> None:
    files.write(observed(data_origin=origin.value), finished(0))
    response = respond(files.reader())
    assert response.proof is ObservationProof.REFUSED
    assert response.refusals == (ObservationRefusal.REPORT_WRONG_ORIGIN,)
    assert response.read is None
    assert response.source.data_origin is None
    assert origin.value not in response.model_dump_json()


def test_allowed_origins_are_the_two_demo_execution_origins_only() -> None:
    assert DataOrigin.SIMULATED in ALLOWED_REPORT_ORIGINS
    assert DataOrigin.XM_REAL not in ALLOWED_REPORT_ORIGINS
    assert DataOrigin.EXTERNAL_HISTORICAL not in ALLOWED_REPORT_ORIGINS
    assert len(ALLOWED_REPORT_ORIGINS) == 2


# --- empreintes attendues ----------------------------------------------------------------------------------------


def test_matching_expected_checksums_keep_the_proof(files: Files) -> None:
    raw_report, raw_issue = files.write(observed(), finished(0))
    assert raw_report is not None and raw_issue is not None
    files.expect([f"{_sha(raw_report)} *{REPORT_NAME}", f"{_sha(raw_issue)}  {ISSUE_NAME}", f"{'0' * 64} *autre.txt"])
    response = respond(files.reader(sums=True))
    assert response.checksums is ChecksumCheck.MATCHED
    assert response.proof is ObservationProof.PROVEN


@pytest.mark.parametrize(
    ("which", "reason"),
    [
        ("report", ObservationRefusal.CHECKSUM_MISMATCH),
        ("issue", ObservationRefusal.CHECKSUM_MISMATCH),
        ("missing", ObservationRefusal.CHECKSUM_MISSING),
        ("duplicate", ObservationRefusal.CHECKSUMS_DUPLICATE_NAME),
        ("garbage", ObservationRefusal.CHECKSUMS_UNREADABLE),
    ],
)
def test_any_checksum_deviation_is_a_refusal_never_observed(
    files: Files, which: str, reason: ObservationRefusal
) -> None:
    raw_report, raw_issue = files.write(observed(), finished(0))
    assert raw_report is not None and raw_issue is not None
    good_report = f"{_sha(raw_report)} *{REPORT_NAME}"
    good_issue = f"{_sha(raw_issue)} *{ISSUE_NAME}"
    lines = {
        "report": [f"{'a' * 64} *{REPORT_NAME}", good_issue],
        "issue": [good_report, f"{'b' * 64} *{ISSUE_NAME}"],
        "missing": [good_report],
        "duplicate": [good_report, good_issue, f"{'c' * 64} *{REPORT_NAME}"],
        "garbage": [good_report, good_issue, "ceci n'est pas une ligne"],
    }[which]
    files.expect(lines)
    response = respond(files.reader(sums=True))
    assert response.checksums is ChecksumCheck.REFUSED
    assert response.proof is ObservationProof.REFUSED
    assert reason in response.refusals
    assert response.read is None


def test_unreadable_checksums_file_is_a_refusal(files: Files) -> None:
    files.write(observed(), finished(0))
    response = respond(files.reader(sums=True))  # fichier d'empreintes jamais écrit
    assert response.checksums is ChecksumCheck.REFUSED
    assert ObservationRefusal.CHECKSUMS_UNREADABLE in response.refusals
    assert response.proof is ObservationProof.REFUSED


def test_checksum_names_match_exactly_not_by_suffix(files: Files) -> None:
    raw_report, raw_issue = files.write(observed(), finished(0))
    assert raw_report is not None and raw_issue is not None
    files.expect([f"{_sha(raw_report)} *copie-{REPORT_NAME}", f"{_sha(raw_issue)} *{ISSUE_NAME}"])
    response = respond(files.reader(sums=True))
    assert ObservationRefusal.CHECKSUM_MISSING in response.refusals


# --- confidentialité et forme de la réponse ----------------------------------------------------------------------


def test_no_number_from_the_report_except_exit_code_and_age(files: Files) -> None:
    files.write(observed(), finished(0))
    for report, issue in ((observed(), finished(0)), (refused(attach_error_code=ATTACH_ERROR), finished(1))):
        files.report.unlink()
        files.issue.unlink()
        files.write(report, issue)
        body = json.loads(respond(files.reader()).model_dump_json())
        paths = {path for path, _ in _numbers(body)}
        assert paths <= {".issue.exit_code", ".read.age_seconds"}, paths


def test_terminal_build_and_attach_code_are_accepted_but_never_shown(files: Files) -> None:
    files.write(refused(attach_error_code=ATTACH_ERROR), finished(1))
    text = respond(files.reader()).model_dump_json()
    assert str(ATTACH_ERROR) not in text
    files.report.unlink()
    files.issue.unlink()
    files.write(observed(), finished(0))
    response = respond(files.reader())
    assert response.proof is ObservationProof.PROVEN
    assert str(BUILD) not in response.model_dump_json()


def test_no_path_and_no_free_text_in_the_response(files: Files) -> None:
    files.write(observed(), finished(0))
    text = respond(files.reader()).model_dump_json()
    for word in (str(files.root), files.root.name, "lecture fictive", "fictive", CONTROLS, SYMBOLS, "4242"):
        assert word not in text, word


@pytest.mark.parametrize("name", ["observation-12345678.json", "obs a.json", "observation-a.issue.json.json"])
def test_unsafe_file_names_are_not_shown(tmp_path: Path, name: str) -> None:
    report = tmp_path / name
    report.write_bytes(_bytes(observed()))
    issue_path_for(report).write_bytes(_bytes(finished(0)))
    response = respond(ObservationReportReader(ObservationSettings(report, None)))
    if name == "observation-a.issue.json.json":
        assert response.report_file == name  # nom sûr : affiché
    else:
        assert response.report_file is None
        assert response.issue_file is None


def test_logs_carry_codes_only(files: Files) -> None:
    stream = io.StringIO()
    configure_logging(stream=stream, service="test-observation", level="DEBUG")
    files.write(observed(balance=123.45), finished(0))
    respond(files.reader())
    text = stream.getvalue()
    assert "REPORT_UNKNOWN_KEY" in text
    for word in (str(files.root), REPORT_NAME, "123.45"):
        assert word not in text, word


def test_reader_writes_nothing(files: Files) -> None:
    files.write(observed(), finished(0))
    before = sorted((p.name, p.stat().st_mtime_ns) for p in files.root.iterdir())
    respond(files.reader())
    assert sorted((p.name, p.stat().st_mtime_ns) for p in files.root.iterdir()) == before


# --- route ---------------------------------------------------------------------------------------------------------


def _client(reader: ObservationReportReader | None) -> TestClient:
    assembler = Assembler(
        FakeRepository(),
        FixedClock(NOW),
        lambda: DeclaredAccounts(Availability.NOT_DEPLOYED),
        observation=reader,
    )
    return TestClient(create_app(assembler), base_url="http://127.0.0.1:8765", raise_server_exceptions=False)


def test_route_serves_the_proven_observation_read_only(files: Files) -> None:
    files.write(observed(), finished(0))
    response = _client(files.reader()).get(f"{API_PREFIX}/observation")
    assert response.status_code == 200
    body = response.json()
    assert body["meta"]["read_only"] is True
    assert body["label"] == HISTORICAL_LABEL
    assert body["proof"] == "PROVEN"
    assert body["read"]["balance_amount"] == AMOUNT_NOT_AVAILABLE
    assert body["read"]["observed_at"].startswith("2026-12-19T21:00:41")
    ObservationResponse.model_validate(body)


def test_route_without_setting_is_not_deployed() -> None:
    body = _client(None).get(f"{API_PREFIX}/observation").json()
    assert body["availability"] == "NOT_DEPLOYED"
    assert body["proof"] is None
    assert body["read"] is None


def test_route_refuses_writes(files: Files) -> None:
    files.write(observed(), finished(0))
    response = _client(files.reader()).post(f"{API_PREFIX}/observation")
    assert response.status_code == 405
