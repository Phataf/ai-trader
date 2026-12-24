"""Lecture de la liste, règles pures, client GitHub et commande de la file de fusion."""

from __future__ import annotations

import io
import json
import re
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
from scripts.merge_queue.github_api import GitHub, GitHubError
from scripts.merge_queue.policy import (
    EXISTING_TESTS,
    OWNER_ONLY,
    SENSITIVE,
    Change,
    Checks,
    evaluate_checks,
    owner_only_areas,
    protection_gaps,
    required_checks,
    required_labels,
)
from scripts.merge_queue.repository import Repository

from tests.merge_queue_support import ROOT, RULES, Bench

pytestmark = pytest.mark.unit

SHA = "a" * 40
OTHER = "b" * 40
VALID = "valable 2026-12-25T06:00Z a 2026-12-26T06:00Z"


def listing(*lines: str) -> str:
    return "\n".join(["LISTE-FUSIONS v1", *lines])


# Liste ---------------------------------------------------------------------------------------------------------------


def test_reads_a_complete_list() -> None:
    approval = parse_approval(
        listing(
            "# commentaire",
            VALID,
            "gel 2026-12-25T20:00Z à 2026-12-25T21:00Z",
            f"221 tete={SHA} inclut=219,218 sensible=mt5,essais",
            f"  207   tete={OTHER}  apres=219 ",
        )
    )
    first, second = approval.entries
    assert (first.number, first.head) == (221, SHA)
    assert first.includes == {219, 218} and first.labels == {"mt5", "essais"}
    assert second.after == {219}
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
        (VALID, f"1 tete={SHA}", f"1 tete={OTHER}"),
        (VALID, f"1 tete={SHA} inclut=2", f"2 tete={OTHER}"),
        (VALID, f"1 tete={SHA} apres=2", f"2 tete={OTHER}"),
        (VALID, f"1 tete={SHA}", "gel demain"),
        (VALID, f"1 tete={SHA}", "gel 2026-12-25T21:00Z a 2026-12-25T20:00Z"),
        ("valable 2026-12-25T06:00Z a 2027-01-25T06:00Z", f"1 tete={SHA}"),
        ("valable 2026-13-25T06:00Z a 2026-12-26T06:00Z", f"1 tete={SHA}"),
    ],
)
def test_a_doubtful_list_is_refused_whole(lines: tuple[str, ...]) -> None:
    with pytest.raises(ApprovalError):
        parse_approval(listing(*lines))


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


def test_every_area_still_exists_in_the_repository() -> None:
    """Un dossier renommé rendrait sa règle muette."""
    for prefix in (prefix for areas in (OWNER_ONLY, SENSITIVE) for prefixes in areas.values() for prefix in prefixes):
        parent, _, stem = prefix.rstrip("/").rpartition("/")
        assert any((ROOT / parent).glob(f"{stem}*")), prefix


def test_labels_and_owner_areas() -> None:
    changes = [Change("M", "tests/unit/test_x.py"), Change("A", "src/traderia/vault/new.py"), Change("M", "uv.lock")]
    assert required_labels(changes) == {"essais", "vault", "dependances"}
    assert required_labels([Change("A", "tests/unit/test_new.py"), Change("M", "docs/TESTING.md")]) == frozenset()
    assert required_labels([Change("M", "ui/src/app/App.test.tsx")]) == {"essais"}
    assert required_labels([Change("D", "ui/src/test/setup.ts")]) == {"essais"}
    assert owner_only_areas([Change("D", "docs/adr/0001.md"), Change("A", "scripts/merge_queue/x.py")]) == {
        "adr",
        "file",
    }
    assert OWNER_ONLY.keys().isdisjoint({*SENSITIVE, EXISTING_TESTS})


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
            raise urllib.error.HTTPError(request.full_url, status, "refus", Message(), None)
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
    ):
        with pytest.raises(GitHubError):
            write()
    assert sent[0] == []


def test_a_merge_carries_the_judged_commit(sent: tuple[list[urllib.request.Request], list[Answer]]) -> None:
    requests, answers = sent
    hub = GitHub("o/r", "jeton", writable=True)
    assert hub.merge(7, SHA)
    data = requests[0].data
    assert isinstance(data, bytes) and json.loads(data) == {"sha": SHA, "merge_method": "merge"}
    assert (requests[0].method, requests[0].full_url) == ("PUT", "https://api.github.com/repos/o/r/pulls/7/merge")
    answers[0] = lambda _request: (409, None)
    assert not hub.merge(7, SHA)
    answers[0] = lambda _request: (502, None)
    with pytest.raises(GitHubError):
        hub.merge(7, SHA)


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
    outside = bench.hub.open(2, {"src/traderia/control/new.py": "y\n"}, parent=inside)
    bench.hub.open(3, {"docs/adr/0099.md": "texte\n"}, draft=True)
    bench.hub.open(4, {"README.md": "autre\nb\nc\n"})
    bench.hub.set_main(bench.git.commit({"README.md": "a changé\nb\nc\n"}, bench.hub.main))
    monkeypatch.setattr(command, "GitHub", lambda *_args: bench.hub)
    monkeypatch.setattr(command, "Repository", lambda _path: Repository(tmp_path, remote=str(tmp_path)))
    period = ["--start", "2026-12-25T06:00Z", "--end", "2026-12-26T06:00Z"]
    freeze = ["--freeze", "2026-12-25T20:00Z", "2026-12-25T21:00Z"]
    assert command.main(["propose", "2", "3", "4", "9", *period, *freeze]) == 0
    text = capsys.readouterr().out
    first, second = parse_approval(text).entries
    assert (first.head, first.includes, first.labels) == (outside, frozenset({1}), frozenset({"control", "essais"}))
    assert second.number == 3 and "# 3 : brouillon ; fusion par le propriétaire : adr" in text
    assert "# 4 : conflit avec main" in text and "# 9 : pas de PR ouverte" in text
    assert digest(text) in text and bench.hub.actions == []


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
    assert job["steps"][0]["with"] == {"fetch-depth": 0, "persist-credentials": False, "ref": "main"}
