"""Échanges avec GitHub par son API officielle, sans dépendance."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Protocol

from scripts.merge_queue.policy import CheckRun, Rule

API: Final = "https://api.github.com"
PAGE: Final = 100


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


class Hub(Protocol):
    def pull(self, number: int) -> Pull: ...
    def open_pulls(self) -> tuple[Pull, ...]: ...
    def check_runs(self, commit: str) -> tuple[CheckRun, ...]: ...
    def main_rules(self) -> Sequence[Rule]: ...
    def update_branch(self, number: int, expected_head: str) -> bool: ...
    def merge(self, number: int, expected_head: str) -> bool: ...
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
    )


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
        request = urllib.request.Request(  # noqa: S310 - adresse https constante
            f"{API}/repos/{self._repository}/{path}",
            data=None if body is None else json.dumps(body).encode(),
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 - même adresse
                return int(response.status), json.loads(response.read() or b"null")
        except urllib.error.HTTPError as error:
            return error.code, None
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
        return _pull(self._get(f"pulls/{number}"), self._repository)

    def open_pulls(self) -> tuple[Pull, ...]:
        return tuple(_pull(data, self._repository) for data in self._pages("pulls?state=open"))

    def check_runs(self, commit: str) -> tuple[CheckRun, ...]:
        return tuple(
            CheckRun(int(run["id"]), str(run["name"]), int(run["app"]["id"]), str(run["status"]), run["conclusion"])
            for run in self._pages(f"commits/{commit}/check-runs?filter=latest", "check_runs")
        )

    def main_rules(self) -> Sequence[Rule]:
        return tuple(self._pages("rules/branches/main"))

    def update_branch(self, number: int, expected_head: str) -> bool:
        status, _ = self._send("PUT", f"pulls/{number}/update-branch", {"expected_head_sha": expected_head})
        return self._accepted(status, {202}, {403, 422}, "update-branch")

    def merge(self, number: int, expected_head: str) -> bool:
        body = {"sha": expected_head, "merge_method": "merge"}
        status, _ = self._send("PUT", f"pulls/{number}/merge", body)
        return self._accepted(status, {200}, {403, 405, 409, 422}, "merge")

    @staticmethod
    def _accepted(status: int, done: set[int], refused: set[int], what: str) -> bool:
        if status in done | refused:
            return status in done
        # Issue inconnue : jamais de second envoi dans la même passe.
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
