"""Échanges avec GitHub par son API officielle, sans dépendance."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Protocol

from scripts.merge_queue.policy import CheckRun, Failure, Rule

API: Final = "https://api.github.com"
PAGE: Final = 100
MAX_REASON: Final = 200
# L'API REST ne sait pas sortir une PR du brouillon.
MARK_READY: Final = (
    "mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id}) { pullRequest { isDraft } } }"
)


class GitHubError(RuntimeError):
    """Réponse inattendue de GitHub : la passe s'arrête, la suivante relit l'état réel."""


@dataclass(frozen=True, slots=True)
class Pull:
    number: int
    is_open: bool
    merged: bool
    draft: bool
    base: str
    head: str
    same_repository: bool
    node: str = ""


@dataclass(frozen=True, slots=True)
class Reply:
    """Réponse à une écriture. ``reason`` est le message de GitHub, sur une ligne, pour le journal."""

    done: bool
    reason: str = ""


class Hub(Protocol):
    def pull(self, number: int) -> Pull: ...
    def open_pulls(self) -> tuple[Pull, ...]: ...
    def check_runs(self, commit: str) -> tuple[CheckRun, ...]: ...
    def failure(self, run: CheckRun) -> Failure: ...
    def main_rules(self) -> Sequence[Rule]: ...
    def update_branch(self, number: int, expected_head: str) -> Reply: ...
    def mark_ready(self, pull: Pull) -> Reply: ...
    def rerun_failed_jobs(self, run: int) -> Reply: ...
    def merge(self, number: int, expected_head: str) -> Reply: ...
    def journal(self) -> tuple[str, ...]: ...
    def write_journal(self, text: str) -> None: ...


def _pull(data: Mapping[str, Any], repository: str) -> Pull:
    source = (data["head"].get("repo") or {}).get("full_name", "")
    return Pull(
        number=int(data["number"]),
        is_open=data["state"] == "open",
        merged=data.get("merged_at") is not None,
        # Un champ absent vaut brouillon : le doute ne fusionne rien.
        draft=bool(data.get("draft", True)),
        base=str(data["base"]["ref"]),
        head=str(data["head"]["sha"]),
        same_repository=str(source).lower() == repository.lower(),
        node=str(data["node_id"]),
    )


def _instant(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text) if text else None


def _json_or_none(error: urllib.error.HTTPError) -> Any:
    try:
        return json.loads(error.read())
    except (OSError, ValueError):
        return None


def _reason(status: int, data: Any) -> str:
    """Message de GitHub, réduit à du texte simple : il part dans un journal public qui lit le Markdown."""
    message = str(data.get("message", "")) if isinstance(data, Mapping) else ""
    plain = " ".join("".join(char for char in message if char not in "@<>`[]#").split())
    return plain[:MAX_REASON] or f"code {status}"


class GitHub:
    """Client REST. Sans ``writable=True``, toute écriture est refusée avant de quitter ce programme."""

    def __init__(
        self,
        repository: str,
        token: str | None = None,
        *,
        writable: bool = False,
        journal_issue: int | None = None,
        journal_author: str | None = None,
    ) -> None:
        self._repository = repository
        self._token = token
        self._writable = writable
        self._journal_issue = journal_issue
        self._journal_author = journal_author

    def _send(self, method: str, path: str, body: Mapping[str, Any] | None = None) -> tuple[int, Any]:
        if method != "GET" and not self._writable:
            raise GitHubError("écriture refusée : ce client est en lecture seule")
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        target = path if path == "graphql" else f"repos/{self._repository}/{path}"
        request = urllib.request.Request(  # noqa: S310 - adresse https constante
            f"{API}/{target}",
            data=None if body is None else json.dumps(body).encode(),
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 - même adresse
                return int(response.status), json.loads(response.read() or b"null")
        except urllib.error.HTTPError as error:
            return error.code, _json_or_none(error)
        except (OSError, ValueError) as error:
            raise GitHubError(f"{method} {path.split('?', 1)[0]} : {type(error).__name__}") from error

    def _get(self, path: str) -> Any:
        status, data = self._send("GET", path)
        if status != 200:
            raise GitHubError(f"GET {path.split('?', 1)[0]} : code {status}")
        return data

    def _pages(self, path: str, key: str | None = None) -> Iterator[Mapping[str, Any]]:
        separator = "&" if "?" in path else "?"
        page = 1
        while True:
            data = self._get(f"{path}{separator}per_page={PAGE}&page={page}")
            items = data if key is None else data[key]
            yield from items
            if len(items) < PAGE:
                return
            page += 1

    def pull(self, number: int) -> Pull:
        status, data = self._send("GET", f"pulls/{number}")
        if status == 404:
            return Pull(number, False, False, True, "", "", False)
        if status != 200:
            raise GitHubError(f"GET pulls/{number} : code {status}")
        return _pull(data, self._repository)

    def open_pulls(self) -> tuple[Pull, ...]:
        return tuple(_pull(data, self._repository) for data in self._pages("pulls?state=open"))

    def check_runs(self, commit: str) -> tuple[CheckRun, ...]:
        return tuple(
            CheckRun(
                id=int(run["id"]),
                name=str(run["name"]),
                app_id=int(run["app"]["id"]),
                status=str(run["status"]),
                conclusion=run["conclusion"],
                started_at=_instant(run.get("started_at")),
            )
            for run in self._pages(f"commits/{commit}/check-runs?filter=latest", "check_runs")
        )

    def failure(self, run: CheckRun) -> Failure:
        """Pour GitHub Actions, un contrôle et sa tâche ont le même identifiant. Une tâche effacée n'a plus d'étapes."""
        status, job = self._send("GET", f"actions/jobs/{run.id}")
        if status == 404:
            return Failure(run=0, attempt=0, finished=True, steps=frozenset())
        if status != 200:
            raise GitHubError(f"GET actions/jobs : code {status}")
        execution = self._get(f"actions/runs/{job['run_id']}")
        return Failure(
            run=int(job["run_id"]),
            attempt=int(execution["run_attempt"]),
            finished=execution["status"] == "completed",
            steps=frozenset(str(step["name"]) for step in job["steps"] if step["conclusion"] == "failure"),
        )

    def main_rules(self) -> Sequence[Rule]:
        return tuple(self._pages("rules/branches/main"))

    def update_branch(self, number: int, expected_head: str) -> Reply:
        answer = self._send("PUT", f"pulls/{number}/update-branch", {"expected_head_sha": expected_head})
        return self._reply(answer, 202, {403, 422}, "update-branch")

    def mark_ready(self, pull: Pull) -> Reply:
        status, data = self._send("POST", "graphql", {"query": MARK_READY, "variables": {"id": pull.node}})
        if status == 200 and data.get("errors"):
            return Reply(False, _reason(status, data["errors"][0]))
        return self._reply((status, data), 200, {401, 403}, "ready-for-review")

    def rerun_failed_jobs(self, run: int) -> Reply:
        return self._reply(self._send("POST", f"actions/runs/{run}/rerun-failed-jobs"), 201, {403}, "rerun")

    def merge(self, number: int, expected_head: str) -> Reply:
        answer = self._send("PUT", f"pulls/{number}/merge", {"sha": expected_head, "merge_method": "merge"})
        return self._reply(answer, 200, {403, 405, 409, 422}, "merge")

    @staticmethod
    def _reply(answer: tuple[int, Any], done: int, refused: set[int], what: str) -> Reply:
        status, data = answer
        if status == done:
            return Reply(True)
        if status in refused:
            return Reply(False, _reason(status, data))
        # Issue inconnue : jamais de second envoi avant d'avoir relu l'état réel.
        raise GitHubError(f"{what} : code {status}")

    def journal(self) -> tuple[str, ...]:
        """Textes déjà écrits par la file. Le dépôt est public : le texte d'un autre auteur ne compte pas."""
        if self._journal_issue is None:
            return ()
        return tuple(
            str(comment["body"])
            for comment in self._pages(f"issues/{self._journal_issue}/comments")
            if (comment.get("user") or {}).get("login") == self._journal_author
        )

    def write_journal(self, text: str) -> None:
        status, _ = self._send("POST", f"issues/{self._journal_issue}/comments", {"body": text})
        if status != 201:
            raise GitHubError(f"journal : code {status}")
