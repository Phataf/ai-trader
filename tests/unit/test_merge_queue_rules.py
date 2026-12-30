"""Lecture de la liste, règles pures, client GitHub et commande de la file de fusion."""

from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from email.message import Message
from pathlib import Path
from typing import Any

import pytest
import yaml
from scripts.merge_queue import __main__ as command
from scripts.merge_queue.approval import ApprovalError, digest, parse_approval
from scripts.merge_queue.github_api import GitHub, GitHubError, Pull, Reply
from scripts.merge_queue.policy import (
    DOCUMENTS,
    OWNER_PATHS,
    PREPARATION,
    Change,
    CheckRun,
    Checks,
    Failure,
    RequiredCheck,
    evaluate_checks,
    owner_only_areas,
    protection_gaps,
    required_checks,
    required_labels,
)
from scripts.merge_queue.repository import Repository

from tests.merge_queue_support import ROOT, RULES, SALT, Bench

pytestmark = pytest.mark.unit

SHA = "a" * 40
OTHER = "b" * 40
VALID = "valable 2026-12-25T06:00Z a 2026-12-26T06:00Z"


def listing(*lines: str) -> str:
    return "\n".join(["LISTE-FUSIONS v1", SALT, *lines])


# Liste ---------------------------------------------------------------------------------------------------------------


def test_reads_a_complete_list() -> None:
    approval = parse_approval(
        listing(
            "# commentaire",
            VALID,
            "gel 2026-12-25T20:00Z à 2026-12-25T21:00Z",
            f"221 tete={SHA} inclut=219,218 sensible=mt5,essais",
            f"  207   tete={OTHER}  apres=219 brouillon=sortir adopte=adr,contrats ",
        )
    )
    first, second = approval.entries
    assert (first.number, first.head) == (221, SHA)
    assert first.includes == {219, 218} and first.labels == {"mt5", "essais"}
    assert not first.leave_draft and first.adopts == frozenset()
    assert second.after == {219} and second.leave_draft and second.adopts == {"adr", "contrats"}
    assert approval.is_open(datetime(2026, 12, 25, 19, 59, tzinfo=UTC))
    assert not approval.is_open(datetime(2026, 12, 25, 20, 0, tzinfo=UTC))
    assert approval.is_open(datetime(2026, 12, 25, 21, 0, tzinfo=UTC))
    assert not approval.is_open(datetime(2026, 12, 26, 6, 0, tzinfo=UTC))


@pytest.mark.parametrize(
    "lines",
    [
        (),
        (VALID,),
        (f"1 tete={SHA}",),
        (VALID, VALID, f"1 tete={SHA}"),
        (VALID, "1 tete=abc1234"),
        (VALID, f"1 tete={SHA.upper()}"),
        (VALID, "1 inclut=2"),
        (VALID, f"1 tete={SHA} force=oui"),
        (VALID, f"1 tete={SHA} tete={OTHER}"),
        (VALID, f"1 tete={SHA} inclut=2,"),
        (VALID, f"1 tete={SHA} brouillon=oui"),
        (VALID, f"1 tete={SHA} adopte=limites"),
        (VALID, f"1 tete={SHA} adopte=adr,regles"),
        (VALID, f"1 tete={SHA} adopte="),
        (VALID, f"1 tete={SHA}", f"1 tete={OTHER}"),
        (VALID, f"1 tete={SHA} inclut=2", f"2 tete={OTHER}"),
        (VALID, f"1 tete={SHA} apres=2", f"2 tete={OTHER}"),
        (VALID, f"1 tete={SHA}", "gel demain"),
        (VALID, f"1 tete={SHA}", "gel 2026-12-25T21:00Z a 2026-12-25T20:00Z"),
        ("valable 2026-12-25T06:00Z a 2027-01-25T06:00Z", f"1 tete={SHA}"),
        ("valable 2026-13-25T06:00Z a 2026-12-26T06:00Z", f"1 tete={SHA}"),
        (VALID, f"1 tete={SHA}", SALT),
        (VALID, f"1 tete={SHA}", "gel 2026-12-26T20:00Z a 2026-12-26T21:00Z"),
        (VALID, f"1 tete={SHA}", "gel 2026-12-24T20:00Z a 2026-12-24T21:00Z"),
    ],
)
def test_a_doubtful_list_is_refused_whole(lines: tuple[str, ...]) -> None:
    with pytest.raises(ApprovalError):
        parse_approval(listing(*lines))


@pytest.mark.parametrize("salt", ["", "alea", "alea 1234", "alea " + "g" * 32])
def test_a_list_without_its_random_value_is_refused(salt: str) -> None:
    with pytest.raises(ApprovalError):
        parse_approval(listing(VALID, f"1 tete={SHA}").replace(SALT, salt))


def test_an_unknown_header_is_refused() -> None:
    with pytest.raises(ApprovalError):
        parse_approval(listing(VALID, f"1 tete={SHA}").replace("v1", "v2"))


def test_a_refusal_never_repeats_the_schedule() -> None:
    with pytest.raises(ApprovalError) as refusal:
        parse_approval(listing(VALID, f"1 tete={SHA}", "gel 2026-12-25T20:00Z jusque 2026-12-25T21:00Z"))
    assert "20:00" not in str(refusal.value)


def test_the_digest_ignores_layout_only() -> None:
    text = listing(VALID, f"1 tete={SHA}")
    assert digest(text) == digest(text.replace("\n", "\r\n\r\n") + "\n# note")
    assert digest(text) != digest(text.replace(SHA, OTHER))


# Règles --------------------------------------------------------------------------------------------------------------


def test_every_reserved_path_still_exists_in_the_repository() -> None:
    """Un dossier renommé rendrait sa règle muette."""
    for prefix in (prefix for prefixes in OWNER_PATHS.values() for prefix in prefixes):
        parent, _, stem = prefix.rstrip("/").rpartition("/")
        assert any((ROOT / parent).glob(f"{stem}*")), prefix


def _seen(path: str, status: str = "A") -> tuple[set[str], set[str]]:
    changes = [Change(status, path)]
    return set(owner_only_areas(changes)), set(required_labels(changes))


def test_every_file_of_the_repository_is_reserved_or_named() -> None:
    git = shutil.which("git")
    assert git is not None
    listed = subprocess.run([git, "-C", str(ROOT), "ls-files", "-z"], capture_output=True, check=True).stdout  # noqa: S603
    paths = [path for path in listed.decode().split("\0") if path]
    silent = {path for path in paths if _seen(path, "M") == (set(), set())}
    assert silent and all(path.startswith("docs/") or path in DOCUMENTS for path in silent)


@pytest.mark.parametrize(
    ("path", "area"),
    [
        ("docs/adr/0099.md", "adr"),
        ("schemas/new.schema.json", "contrats"),
        ("src/traderia/storage/db/migrations/versions/0099.py", "migrations"),
        ("config/compliance.yaml", "limites"),
        ("config/keys/owner.pub", "limites"),
        ("docs/chantiers/COORDINATION.md", "regles"),
        ("docs/runbook/protection-branche-main.md", "regles"),
        ("src/traderia/lab/CLAUDE.md", "regles"),
        (".claude/settings.json", "regles"),
        ("ui/.claude/settings.json", "regles"),
        ("docs/runbook/file-de-fusion.md", "file"),
        ("tests/merge_queue_support.py", "file"),
        ("pyproject.toml", "controles"),
        ("pytest.ini", "controles"),
        ("setup.cfg", "controles"),
        ("un-outil-futur.toml", "controles"),
        ("tests/conftest.py", "controles"),
        ("tests/unit/Conftest.py", "controles"),
        ("src/traderia/lab/ruff.toml", "controles"),
        ("docs/.gitattributes", "controles"),
        ("scripts/check_branch_coverage.py", "controles"),
        ("ui/scripts/browser-check.mjs", "controles"),
        ("ui/package.json", "controles"),
        ("ui/vitest.config.ts", "controles"),
        ("ui/.npmrc", "controles"),
    ],
)
def test_a_new_file_that_changes_a_rule_or_a_check_is_reserved(path: str, area: str) -> None:
    assert _seen(path) == ({area}, set())


@pytest.mark.parametrize(
    ("path", "label"),
    [
        ("src/traderia/core/signing.py", "core"),
        ("src/traderia/dossier_futur/x.py", "dossier_futur"),
        ("src/traderia/module_futur.py", "module_futur"),
        ("config/calendar/x.yaml", "config"),
        ("ui/src/app/App.tsx", "ui"),
        ("ui/index.html", "ui"),
        ("mql5/Guardian.mq5", "mql5"),
        ("dossier_futur/x", "dossier_futur"),
        ("uv.lock", "dependances"),
    ],
)
def test_any_other_code_is_named_by_its_folder(path: str, label: str) -> None:
    assert _seen(path) == (set(), {label})


def test_only_documentation_and_new_tests_pass_unnamed() -> None:
    for path in ("tests/unit/test_new.py", "ui/src/app/New.test.tsx"):
        assert _seen(path) == (set(), set())
        assert _seen(path, "M") == _seen(path, "D") == (set(), {"essais"})
    assert _seen("ui/src/test/setup.ts", "M") == (set(), {"essais"})
    for path in ("docs/changelog.d/x.md", "docs/reports/x.md", "README.md", "CHANGELOG.md"):
        assert _seen(path, "M") == (set(), set())


def test_every_script_run_by_the_checks_is_reserved() -> None:
    package = json.loads((ROOT / "ui/package.json").read_text(encoding="utf-8"))["scripts"]
    lines = [f"ui/{script}" for command in package.values() for script in re.findall(r"scripts/[\w./-]+", command)]
    for workflow in (ROOT / ".github/workflows").glob("*.yml"):
        steps = [
            step
            for job in yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"].values()
            for step in job["steps"]
        ]
        lines += [script for step in steps for script in re.findall(r"scripts/[\w./-]+", step.get("run", ""))]
    assert "scripts/check_branch_coverage.py" in lines
    assert {path for path in lines if not _seen(path)[0]} == set()


def test_each_preparation_step_exists_and_runs_nothing_of_the_project() -> None:
    """Une étape renommée ne serait plus relancée ; une étape qui lance le projet cacherait un vrai échec."""
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
    # GitHub ajoute ces deux étapes lui-même, la seconde quand la tâche déclare un service.
    added = {"Set up job", "Initialize containers"}
    assert "services" in jobs["integration-pg"]
    named = {step["name"]: step["run"] for job in jobs.values() for step in job["steps"] if {"name", "run"} <= {*step}}
    assert PREPARATION - added and PREPARATION - added <= named.keys()
    for name in PREPARATION - added:
        assert not re.search(r"\b(uv|python3?|pytest|npm|scripts)\b", named[name])


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "skipped", "neutral", "timed_out", None])
def test_any_other_end_than_success_is_red(conclusion: str | None) -> None:
    check = RequiredCheck("ui", 15368)
    assert evaluate_checks([check], [CheckRun(1, "ui", 15368, "completed", conclusion)])[0] is Checks.RED


def test_no_required_check_is_never_green() -> None:
    assert evaluate_checks((), ())[0] is Checks.MISSING


def test_the_reference_names_the_five_checks_of_the_workflow() -> None:
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
    names = {
        f"{job} ({system})" if system else job
        for job, body in jobs.items()
        for system in body.get("strategy", {}).get("matrix", {}).get("os", [None])
    }
    assert {check.name for check in required_checks(RULES)} == names


def _with(kind: str, **parameters: Any) -> list[Any]:
    return [
        rule if rule["type"] != kind else {**rule, "parameters": {**rule["parameters"], **parameters}} for rule in RULES
    ]


@pytest.mark.parametrize(
    "live",
    [
        _with("required_status_checks", strict_required_status_checks_policy=False),
        _with("required_status_checks", required_status_checks=[{"context": "ui", "integration_id": 15368}]),
        _with("pull_request", required_review_thread_resolution=False),
        _with("pull_request", dismiss_stale_reviews_on_push=None),
        [],
    ],
)
def test_a_weaker_protection_is_seen(live: list[Any]) -> None:
    assert protection_gaps(live, RULES)


def test_an_equal_or_stricter_protection_is_accepted() -> None:
    assert protection_gaps(RULES, RULES) == ()
    assert protection_gaps(_with("pull_request", required_approving_review_count=1), RULES) == ()


# Client GitHub -------------------------------------------------------------------------------------------------------


DRAFT = Pull(7, True, False, True, "main", SHA, True, "PR_7")
Answer = Callable[[urllib.request.Request], tuple[int, Any]]


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> tuple[list[urllib.request.Request], list[Answer]]:
    requests: list[urllib.request.Request] = []
    answers: list[Answer] = [lambda _request: (200, [])]

    class Response(io.BytesIO):
        status = 200

    def urlopen(request: urllib.request.Request, timeout: float) -> Response:
        requests.append(request)
        status, body = answers[0](request)
        if status >= 400:
            detail = io.BytesIO(json.dumps(body).encode())
            raise urllib.error.HTTPError(request.full_url, status, "refus", Message(), detail)
        response = Response(json.dumps(body).encode())
        response.status = status
        return response

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return requests, answers


def test_a_read_only_client_sends_no_write(sent: tuple[list[urllib.request.Request], list[Answer]]) -> None:
    hub = GitHub("o/r")
    for write in (
        lambda: hub.merge(1, SHA),
        lambda: hub.update_branch(1, SHA),
        lambda: hub.write_journal("texte"),
        lambda: hub.mark_ready(DRAFT),
        lambda: hub.rerun_failed_jobs(1),
    ):
        with pytest.raises(GitHubError):
            write()
    assert sent[0] == []


def test_a_merge_carries_the_judged_commit(sent: tuple[list[urllib.request.Request], list[Answer]]) -> None:
    requests, answers = sent
    hub = GitHub("o/r", "jeton", writable=True)
    assert hub.merge(7, SHA).done
    data = requests[0].data
    assert isinstance(data, bytes) and json.loads(data) == {"sha": SHA, "merge_method": "merge"}
    assert (requests[0].method, requests[0].full_url) == ("PUT", "https://api.github.com/repos/o/r/pulls/7/merge")
    answers[0] = lambda _request: (409, None)
    assert hub.merge(7, SHA) == Reply(False, "code 409")
    answers[0] = lambda _request: (502, None)
    with pytest.raises(GitHubError):
        hub.merge(7, SHA)


def test_the_reason_of_a_refusal_is_plain_text(sent: tuple[list[urllib.request.Request], list[Answer]]) -> None:
    """Il part dans un ticket public : ni mention, ni lien, ni page entière."""
    sent[1][0] = lambda _request: (405, {"message": "Refus <b>de</b> @tous\n[ici](x) " + "z" * 500})
    reason = GitHub("o/r", "jeton", writable=True).merge(7, SHA).reason
    assert reason.startswith("Refus b") and len(reason) == 200
    assert not set(reason) & set("@<>`[]#\n")


def test_a_draft_is_left_through_the_only_door_github_offers(
    sent: tuple[list[urllib.request.Request], list[Answer]],
) -> None:
    requests, answers = sent
    hub = GitHub("o/r", "jeton", writable=True)
    answers[0] = lambda _request: (200, {"data": {}})
    assert hub.mark_ready(DRAFT) == Reply(True)
    data = requests[0].data
    assert isinstance(data, bytes) and requests[0].full_url == "https://api.github.com/graphql"
    body = json.loads(data)
    assert body["variables"] == {"id": "PR_7"} and "markPullRequestReadyForReview" in body["query"]
    # GraphQL répond 200 même quand il refuse.
    answers[0] = lambda _request: (200, {"errors": [{"message": "Resource not accessible"}]})
    assert hub.mark_ready(DRAFT) == Reply(False, "Resource not accessible")


def test_a_failed_check_is_read_from_its_job(sent: tuple[list[urllib.request.Request], list[Answer]]) -> None:
    steps = [{"name": "Set up job", "conclusion": "success"}, {"name": "ui", "conclusion": "failure"}]
    requests, answers = sent
    red = CheckRun(5, "ui", 15368, "completed", "failure")

    def answer(request: urllib.request.Request) -> tuple[int, Any]:
        if request.full_url.endswith("/actions/jobs/5"):
            return 200, {"run_id": 9, "steps": steps}
        return 200, {"run_attempt": 2, "status": "completed"}

    answers[0] = answer
    hub = GitHub("o/r", "jeton", writable=True)
    assert hub.failure(red) == Failure(9, 2, True, frozenset({"ui"}))
    answers[0] = lambda _request: (404, None)
    assert not hub.failure(red).is_preparation
    answers[0] = lambda _request: (201, None)
    assert hub.rerun_failed_jobs(9).done
    assert requests[-1].full_url == "https://api.github.com/repos/o/r/actions/runs/9/rerun-failed-jobs"


def test_an_unknown_number_is_a_closed_pull_request(sent: tuple[list[urllib.request.Request], list[Answer]]) -> None:
    sent[1][0] = lambda _request: (404, None)
    unknown = GitHub("o/r").pull(9999)
    assert not unknown.is_open and not unknown.merged
    sent[1][0] = lambda _request: (500, None)
    with pytest.raises(GitHubError):
        GitHub("o/r").pull(9999)


def test_an_unreadable_answer_stops_the_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    def timeout(*_args: object, **_options: object) -> None:
        raise TimeoutError

    monkeypatch.setattr(urllib.request, "urlopen", timeout)
    with pytest.raises(GitHubError):
        GitHub("o/r").main_rules()


def test_the_journal_ignores_other_authors(sent: tuple[list[urllib.request.Request], list[Answer]]) -> None:
    sent[1][0] = lambda _request: (
        200,
        [{"body": "faux", "user": {"login": "passant"}}, {"body": "vrai", "user": {"login": "file[bot]"}}],
    )
    assert GitHub("o/r", journal_issue=3, journal_author="file[bot]").journal() == ("vrai",)


def test_every_page_is_read(sent: tuple[list[urllib.request.Request], list[Answer]]) -> None:
    requests, answers = sent
    answers[0] = lambda request: (200, [{"type": "x"}] * (100 if request.full_url.endswith("&page=1") else 3))
    assert len(GitHub("o/r").main_rules()) == 103
    assert len(requests) == 2


# Commande ------------------------------------------------------------------------------------------------------------


@pytest.fixture
def environment(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in ("LISTE_FUSIONS", "GEL", "JOURNAL", "APP_SLUG", "GH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setattr(command, "_now", lambda: datetime(2026, 12, 25, 12, 0, tzinfo=UTC))
    return monkeypatch


@pytest.mark.usefixtures("environment")
def test_without_a_list_nothing_is_read(sent: tuple[list[urllib.request.Request], list[Answer]]) -> None:
    assert command.main(["pass"]) == 0 and sent[0] == []


@pytest.mark.parametrize(
    ("freeze", "execute"), [(None, False), ("oui", False), ("Non", False), (" non", False), ("", False), ("non", True)]
)
def test_only_the_exact_word_opens_the_queue(
    environment: pytest.MonkeyPatch, freeze: str | None, execute: bool
) -> None:
    seen: list[bool] = []

    class Spy:
        def __init__(self, **options: Any) -> None:
            seen.append(options["execute"])

        def run(self) -> None: ...

    environment.setattr(command, "Queue", Spy)
    environment.setenv("LISTE_FUSIONS", listing(VALID, f"1 tete={SHA}"))
    environment.setenv("JOURNAL", "3")
    environment.setenv("APP_SLUG", "file")
    if freeze is not None:
        environment.setenv("GEL", freeze)
    assert command.main(["pass"]) == 0 and seen == [execute]


def test_without_a_journal_the_queue_does_not_act(environment: pytest.MonkeyPatch) -> None:
    environment.setenv("LISTE_FUSIONS", listing(VALID, f"1 tete={SHA}"))
    environment.setenv("GEL", "non")
    with pytest.raises(SystemExit):
        command.main(["pass"])


@pytest.mark.parametrize(
    ("text", "line"),
    [
        (listing("illisible"), "liste refusée"),
        (listing("valable 2026-12-24T06:00Z a 2026-12-25T06:00Z", f"1 tete={SHA}"), "la liste a expiré"),
    ],
)
def test_an_unusable_list_only_writes_to_the_journal(
    environment: pytest.MonkeyPatch,
    sent: tuple[list[urllib.request.Request], list[Answer]],
    text: str,
    line: str,
) -> None:
    requests, answers = sent
    answers[0] = lambda request: (200, []) if request.method == "GET" else (201, {})
    environment.setenv("LISTE_FUSIONS", text)
    environment.setenv("JOURNAL", "3")
    environment.setenv("APP_SLUG", "file")
    assert command.main(["pass"]) == 0 and requests == []
    environment.setenv("GEL", "non")
    assert command.main(["pass"]) == 0
    writes = [request for request in requests if request.method != "GET"]
    assert [request.full_url for request in writes] == ["https://api.github.com/repos/o/r/issues/3/comments"]
    data = writes[0].data
    assert isinstance(data, bytes) and line in json.loads(data)["body"]


def test_a_proposed_list_can_be_read_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bench = Bench(tmp_path)
    inside = bench.hub.open(1, {"tests/test_x.py": "2\n"})
    old = bench.hub.open(5, {"docs/e.md": "e\n"})
    bench.hub.open(6, {"docs/f.md": "f\n"}, parent=old)
    bench.hub.push(5, bench.git.commit({"docs/g.md": "g\n"}, old))
    bench.hub.open(7, {"docs/h.md": "h\n"}, parent=bench.hub.pulls[6].head)
    outside = bench.hub.open(2, {"src/traderia/control/new.py": "y\n"}, parent=inside)
    bench.hub.open(3, {"docs/adr/0099.md": "texte\n"}, draft=True)
    bench.hub.open(4, {"README.md": "autre\nb\nc\n"})
    bench.hub.set_main(bench.git.commit({"README.md": "a changé\nb\nc\n"}, bench.hub.main))
    monkeypatch.setattr(command, "GitHub", lambda *_args: bench.hub)
    monkeypatch.setattr(command, "Repository", lambda _path: Repository(tmp_path, remote=str(tmp_path)))
    period = ["--start", "2026-12-25T06:00Z", "--end", "2026-12-26T06:00Z"]
    freeze = ["--freeze", "2026-12-25T20:00Z", "2026-12-25T21:00Z"]
    assert command.main(["propose", "2", "1", "3", "4", "9", "5", "6", *period, *freeze]) == 0
    text = capsys.readouterr().out
    first, second, third, fourth = parse_approval(text).entries
    assert (first.head, first.includes, first.labels) == (outside, frozenset({1}), frozenset({"control", "essais"}))
    assert second.number == 3 and "# 3 : bloquée, en brouillon" in text
    assert "# 3 : à fusionner par le propriétaire : adr" in text
    assert "# 4 : conflit avec main" in text and "# 9 : pas de PR ouverte" in text
    assert (third.number, third.after) == (5, frozenset()) and (fourth.number, fourth.after) == (6, frozenset({5}))
    assert "# 5 : bloquée, partage des commits avec la PR 7" in text and "avec la PR 6" not in text
    assert "# 1 : déjà dans une ligne précédente" in text
    assert "# gel : vendredi 25/12/2026 à 20:00 UTC, durée 60 minutes" in text
    wrong_day = ["--freeze", "2026-12-28T20:00Z", "2026-12-28T21:00Z"]
    assert command.main(["propose", "2", *period, *wrong_day]) == 1
    assert "LISTE INUTILISABLE : un gel est entièrement hors" in capsys.readouterr().out
    assert digest(text) in text and bench.hub.actions == []


def test_a_proposal_shows_what_the_list_would_allow_and_what_would_suspend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bench = Bench(tmp_path)
    bench.hub.open(1, {"docs/adr/0099.md": "texte\n", "schemas/A.schema.json": "{}\n"}, draft=True)
    bench.hub.open(2, {"pytest.ini": "x\n", "docs/adr/0098.md": "texte\n"})
    bench.hub.open(3, {"README.md": "a\ntrois\nc\n"})
    bench.hub.open(4, {"README.md": "a\nquatre\nc\n"})
    bench.hub.open(5, {"README.md": "a\ncinq\nc\n"}, draft=True)
    bench.hub.break_preparation(bench.hub.pulls[3].head)
    bench.finish_checks(4, ui="failure")
    monkeypatch.setattr(command, "GitHub", lambda *_args: bench.hub)
    monkeypatch.setattr(command, "Repository", lambda _path: Repository(tmp_path, remote=str(tmp_path)))
    period = ["--start", "2026-12-25T06:00Z", "--end", "2026-12-26T06:00Z"]
    grants = ["--ready", "1", "3", "--adopt", "1", "2", "3"]
    assert command.main(["propose", "1", "2", "3", "4", "5", *grants, *period]) == 0
    text = capsys.readouterr().out
    entries = {entry.number: entry for entry in parse_approval(text).entries}
    assert entries[1].leave_draft and entries[1].adopts == {"adr", "contrats"}
    assert "# 1 : adoption par la liste : docs/adr/0099.md" in text
    assert "# 1 : adoption par la liste : schemas/A.schema.json" in text
    assert entries[2].adopts == {"adr"} and "# 2 : à fusionner par le propriétaire : controles" in text
    # PR 3 n'est ni un brouillon ni un texte à adopter : les options n'écrivent rien pour elle.
    assert not entries[3].leave_draft and entries[3].adopts == frozenset()
    assert "# 3 : contrôle rouge, panne de préparation, la file la relancera : integration-pg" in text
    assert "# 4 : conflit attendu avec une PR placée avant elle" in text
    assert "# 4 : contrôle rouge, à corriger par le chantier : ui" in text
    assert not entries[5].leave_draft and "# 5 : bloquée, en brouillon" in text and "# 5 : conflit" not in text


def test_the_public_log_is_the_same_during_a_freeze(
    tmp_path: Path, environment: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bench = Bench(tmp_path)
    head = bench.hub.open(1, {"docs/a.md": "a\n"})
    waiting = bench.hub.open(2, {"docs/b.md": "b\n"})
    bench.hub.runs[waiting] = ()
    environment.setattr(command, "GitHub", lambda *_args, **_options: bench.hub)
    environment.setattr(command, "Repository", lambda _path: Repository(tmp_path, remote=str(tmp_path)))
    environment.setenv("JOURNAL", "3")
    environment.setenv("APP_SLUG", "file")
    environment.setenv("GEL", "non")
    outputs = []
    frozen = "gel 2026-12-25T11:00Z a 2026-12-25T13:00Z"
    future = "valable 2026-12-25T18:00Z a 2026-12-26T06:00Z"
    for lines in ((VALID, frozen, f"1 tete={head}"), (future, f"1 tete={head}"), (VALID, f"2 tete={waiting}")):
        environment.setenv("LISTE_FUSIONS", listing(*lines))
        assert command.main(["pass"]) == 0
        outputs.append(capsys.readouterr().out)
    assert bench.hub.actions == [] and outputs == ["Passe terminée.\n"] * 3
    environment.setenv("GEL", "oui")
    assert command.main(["pass"]) == 0
    assert "PR 2 : contrôles en cours" in capsys.readouterr().out


# Workflow ------------------------------------------------------------------------------------------------------------


WORKFLOW = Path(".github/workflows/merge-queue.yml")


def test_the_workflow_keeps_its_guards() -> None:
    text = (ROOT / WORKFLOW).read_text(encoding="utf-8")
    workflow = yaml.safe_load(text)
    job = workflow["jobs"]["pass"]
    assert workflow["permissions"] == {}
    assert job["permissions"] == {"contents": "read"}
    assert job["if"] == "vars.FILE_DE_FUSION == 'active' && github.ref == 'refs/heads/main'"
    assert job["environment"] == {"name": "fusions", "deployment": False}
    assert workflow["concurrency"] == {"group": "merge-queue", "cancel-in-progress": False}
    # yaml lit la clé « on » comme un booléen ; une PR ne doit jamais lancer un travail qui détient la clé.
    assert set(workflow[True]) == {"workflow_run", "schedule", "workflow_dispatch"}
    uses = re.findall(r"uses: (\S+)", text)
    assert uses and all(re.fullmatch(r"actions/[\w-]+@[0-9a-f]{40}", use) for use in uses)
    # Un événement ne s'écrit jamais dans un script : seules des variables d'environnement fixes y passent.
    assert "${{" not in "".join(step.get("run", "") for step in job["steps"])
    rights = {name: value for name, value in job["steps"][1]["with"].items() if name.startswith("permission-")}
    assert rights == {
        "permission-actions": "write",
        "permission-checks": "read",
        "permission-contents": "write",
        "permission-issues": "write",
        "permission-pull-requests": "write",
    }
    assert job["steps"][0]["with"] == {"fetch-depth": 0, "persist-credentials": False, "ref": "main"}
