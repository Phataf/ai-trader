"""Banc de la file de fusion : un vrai dépôt git jetable et un GitHub factice qui y crée de vraies fusions."""

from __future__ import annotations

import itertools
import json
import os
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

from scripts.merge_queue.approval import parse_approval
from scripts.merge_queue.engine import Queue
from scripts.merge_queue.github_api import Pull, Reply
from scripts.merge_queue.policy import CheckRun, Failure, Rule
from scripts.merge_queue.repository import Repository

ROOT: Final = Path(__file__).resolve().parents[1]
RULES: Final[Sequence[Rule]] = json.loads((ROOT / "ops/github/ruleset-main.json").read_text(encoding="utf-8"))["rules"]
ACTIONS_APP: Final = 15368
CHECKS: Final = ("quality (ubuntu-latest)", "quality (windows-latest)", "secrets-scan", "integration-pg", "ui")
SALT: Final = "alea " + "0" * 32
NOW: Final = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
REFUSED: Final = Reply(False, "refus du banc")
_SECONDS: Final = int(NOW.timestamp())


class Git:
    """Écrit des commits sans copie de travail, dans un seul dépôt qui sert aussi de dépôt distant."""

    def __init__(self, path: Path) -> None:
        git = shutil.which("git")
        assert git is not None
        self._git = git
        self.path = path
        self.run("init", "--quiet", "--bare", ".")

    def run(self, *args: str, stdin: str | None = None) -> str:
        done = subprocess.run(  # noqa: S603 - git du poste, arguments du test
            [self._git, "-C", str(self.path), "-c", "user.name=banc", "-c", "user.email=banc@example.invalid", *args],
            input=None if stdin is None else stdin.encode(),
            capture_output=True,
            check=True,
            env={
                **os.environ,
                "GIT_AUTHOR_DATE": f"{_SECONDS} +0000",
                "GIT_COMMITTER_DATE": f"{_SECONDS} +0000",
            },
        )
        return done.stdout.decode().strip()

    def commit(self, files: Mapping[str, str | None], *parents: str) -> str:
        """Commit dont l'arbre est celui du premier parent, avec ces fichiers écrits ou retirés (``None``)."""
        stream = ["commit refs/banc", "mark :1", f"committer banc <banc@example.invalid> {_SECONDS} +0000", "data 0"]
        stream += [f"{word} {parent}" for word, parent in zip(("from", "merge"), parents, strict=False)]
        for path, text in files.items():
            stream += [f"D {path}"] if text is None else [f"M 100644 inline {path}", f"data {len(text.encode())}", text]
        reset = "" if parents else "reset refs/banc\n\n"
        return self.run("fast-import", "--quiet", "--force", stdin=reset + "\n".join([*stream, "", "get-mark :1", ""]))

    def commit_tree(self, tree: str, *parents: str) -> str:
        return self.run("commit-tree", tree, *(part for parent in parents for part in ("-p", parent)), "-m", "banc")

    def merge(self, first: str, second: str) -> str:
        return self.commit_tree(self.run("merge-tree", "--write-tree", first, second).split("\n")[0], first, second)


@dataclass
class FakeGitHub:
    """GitHub factice : règle ``strict`` et empreinte attendue vérifiées comme sur le vrai."""

    git: Git
    pulls: dict[int, Pull] = field(default_factory=dict)
    runs: dict[str, tuple[CheckRun, ...]] = field(default_factory=dict)
    rules: Sequence[Rule] = field(default_factory=lambda: RULES)
    comments: list[str] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    refuse: set[int] = field(default_factory=set)
    failures: dict[int, Failure] = field(default_factory=dict)
    ids: itertools.count[int] = field(default_factory=lambda: itertools.count(1))

    @property
    def main(self) -> str:
        return self.git.run("rev-parse", "refs/heads/main")

    def set_main(self, commit: str) -> None:
        self.git.run("update-ref", "refs/heads/main", commit)

    def open(self, number: int, files: Mapping[str, str | None], *, parent: str | None = None, **state: Any) -> str:
        head = self.git.commit(files, parent or self.main)
        self.pulls[number] = replace(Pull(number, True, False, False, "main", head, True, f"PR_{number}"), **state)
        self.push(number, head)
        self.report(head)
        return head

    def push(self, number: int, head: str) -> None:
        self.git.run("update-ref", f"refs/pull/{number}/head", head)
        self.pulls[number] = replace(self.pulls[number], head=head)

    def break_preparation(self, commit: str, *steps: str, attempt: int = 1, finished: bool = True) -> int:
        """Contrôles rendus, sauf integration-pg dont ces étapes ont échoué ; renvoie son exécution."""
        self.report(commit, integration_pg="failure")
        red = next(run for run in reversed(self.runs[commit]) if run.conclusion == "failure")
        self.failures[red.id] = Failure(red.id, attempt, finished, frozenset(steps or {"Initialize containers"}))
        return red.id

    def report(self, commit: str, **conclusions: str | None) -> None:
        """Résultats des contrôles : tous verts, sauf ceux nommés (``None`` : en cours)."""
        by_name = {name: conclusions.get(name.split(" ")[0].replace("-", "_"), "success") for name in CHECKS}
        self.runs[commit] = (
            *self.runs.get(commit, ()),
            *(
                CheckRun(next(self.ids), name, ACTIONS_APP, "completed" if result else "in_progress", result, NOW)
                for name, result in by_name.items()
            ),
        )

    # Port Hub

    def pull(self, number: int) -> Pull:
        return self.pulls[number]

    def open_pulls(self) -> tuple[Pull, ...]:
        return tuple(pull for pull in self.pulls.values() if pull.is_open)

    def check_runs(self, commit: str) -> tuple[CheckRun, ...]:
        return self.runs.get(commit, ())

    def failure(self, run: CheckRun) -> Failure:
        return self.failures.get(run.id, Failure(run.id, 1, True, frozenset({"uv run --locked pytest"})))

    def main_rules(self) -> Sequence[Rule]:
        return self.rules

    def update_branch(self, number: int, expected_head: str) -> Reply:
        if number in self.refuse or self.pulls[number].head != expected_head:
            return REFUSED
        self.actions.append(f"update {number}")
        self.push(number, self.git.merge(expected_head, self.main))
        return Reply(True)

    def mark_ready(self, pull: Pull) -> Reply:
        if pull.number in self.refuse:
            return REFUSED
        self.actions.append(f"ready {pull.number}")
        self.pulls[pull.number] = replace(self.pulls[pull.number], draft=False)
        return Reply(True)

    def rerun_failed_jobs(self, run: int) -> Reply:
        if run in self.refuse:
            return REFUSED
        self.actions.append(f"rerun {run}")
        for commit, runs in self.runs.items():
            if any(known.id == run for known in runs):
                self.report(commit, integration_pg=None)
                break
        return Reply(True)

    def merge(self, number: int, expected_head: str) -> Reply:
        head = self.pulls[number].head
        up_to_date = self.git.run("merge-base", self.main, head) == self.main
        if number in self.refuse or head != expected_head or not up_to_date or self.pulls[number].draft:
            return REFUSED
        self.actions.append(f"merge {number}")
        self.set_main(self.git.merge(self.main, head))
        for pull in self.open_pulls():
            if self.git.run("merge-base", self.main, pull.head) == pull.head:
                self.pulls[pull.number] = replace(pull, is_open=False, merged=True)
        return Reply(True)

    def journal(self) -> tuple[str, ...]:
        return tuple(self.comments)

    def write_journal(self, text: str) -> None:
        self.comments.append(text)


class Bench:
    def __init__(self, path: Path) -> None:
        self.git = Git(path)
        self.hub = FakeGitHub(self.git)
        self.hub.set_main(self.git.commit({"README.md": "a\nb\nc\n", "src/x.py": "x = 1\n", "tests/test_x.py": "1\n"}))
        self.hub.report(self.hub.main)
        self.now = NOW
        self.said: list[str] = []

    def run(self, *entries: str, execute: bool = True, freeze: str = "") -> list[str]:
        """Une passe avec cette liste ; renvoie les seules actions de cette passe."""
        validity = f"valable {NOW - timedelta(hours=1):%Y-%m-%dT%H:%MZ} a {NOW + timedelta(hours=12):%Y-%m-%dT%H:%MZ}"
        text = "\n".join(["LISTE-FUSIONS v1", SALT, validity, freeze, *entries])
        before = len(self.hub.actions)
        self.said = []
        Queue(
            hub=self.hub,
            repository=Repository(self.git.path, remote=str(self.git.path)),
            approval=parse_approval(text),
            expected_rules=RULES,
            clock=lambda: self.now,
            owner="proprietaire",
            execute=execute,
            say=self.said.append,
        ).run()
        return self.hub.actions[before:]

    def finish_checks(self, number: int, **conclusions: str | None) -> None:
        self.hub.report(self.hub.pulls[number].head, **conclusions)

    @property
    def journal(self) -> str:
        return "\n".join(self.hub.comments)
