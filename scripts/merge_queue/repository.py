"""Lectures git : ce qu'une PR change vraiment et ce qui a bougé depuis l'approbation.

Aucun fichier d'une PR n'est extrait ni exécuté : seuls les objets git sont lus.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from scripts.merge_queue.policy import Change

MAIN_REF: Final = "refs/merge-queue/main"
MAX_UPDATES: Final = 100


class GitError(RuntimeError):
    """Commande git en échec : la passe s'arrête, rien n'est décidé sur une lecture douteuse."""


@dataclass(frozen=True, slots=True)
class Shared:
    """Autres PR dont une branche contient du travail pas encore dans ``main``."""

    whole: frozenset[int]
    partial: frozenset[int]


class Repository:
    def __init__(self, path: Path, remote: str = "origin") -> None:
        git = shutil.which("git")
        if git is None:
            raise GitError("git introuvable")
        self._git = git
        self._path = path
        self._remote = remote

    def _run(self, *args: str, accept: frozenset[int] = frozenset({0})) -> tuple[int, str]:
        done = subprocess.run(  # noqa: S603 - git du système, arguments construits ici, jamais par un interpréteur
            [self._git, "-C", str(self._path), *args],
            capture_output=True,
            check=False,
            timeout=300,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"},
        )
        if done.returncode not in accept:
            raise GitError(f"git {args[0]} : code {done.returncode}")
        return done.returncode, done.stdout.decode("utf-8", errors="surrogateescape")

    def fetch(self, numbers: Iterable[int]) -> None:
        pulls = [f"+refs/pull/{number}/head:{self.pull_ref(number)}" for number in sorted(set(numbers))]
        self._run("fetch", "--quiet", "--no-tags", self._remote, f"+refs/heads/main:{MAIN_REF}", *pulls)

    @staticmethod
    def pull_ref(number: int) -> str:
        return f"refs/merge-queue/pull/{number}"

    def commit(self, ref: str) -> str:
        return self._run("rev-parse", "--verify", f"{ref}^{{commit}}")[1].strip()

    def _tree(self, commit: str) -> str:
        return self._run("rev-parse", "--verify", f"{commit}^{{tree}}")[1].strip()

    def committed_at(self, commit: str) -> datetime:
        return datetime.fromtimestamp(int(self._run("show", "-s", "--format=%ct", commit)[1]), tz=UTC)

    def is_ancestor(self, older: str, newer: str) -> bool:
        return self._run("merge-base", "--is-ancestor", older, newer, accept=frozenset({0, 1}))[0] == 0

    def shared_work(self, head: str, others: Mapping[int, str], main: str) -> Shared:
        """``partial`` : des commits communs hors de ``main``, mais pas la version actuelle de l'autre PR.

        C'est le cas quand l'autre PR a reçu un commit de plus : ses anciens commits sont toujours dans la branche.
        Une PR qui contient déjà toute la branche ``head`` ne compte pas : c'est elle qui dépend de ``head``.
        """
        whole: set[int] = set()
        partial: set[int] = set()
        for number, other in others.items():
            bases = self._run("merge-base", "--all", head, other, accept=frozenset({0, 1}))[1].split()
            if all(self.is_ancestor(base, main) for base in bases):
                continue
            if other in bases:
                whole.add(number)
            elif head not in bases:
                partial.add(number)
        return Shared(frozenset(whole), frozenset(partial))

    def merged_tree(self, first: str, second: str) -> str | None:
        """Arbre de la fusion automatique, ou ``None`` en cas de conflit."""
        code, output = self._run("merge-tree", "--write-tree", first, second, accept=frozenset({0, 1}))
        return output.split("\n", 1)[0] if code == 0 else None

    def trial_merge(self, first: str, second: str) -> str | None:
        """Commit de cette fusion, gardé dans le seul dépôt local, ou ``None`` en cas de conflit."""
        tree = self.merged_tree(first, second)
        if tree is None:
            return None
        identity = ("-c", "user.name=merge-queue", "-c", "user.email=merge-queue@example.invalid")
        return self._run(*identity, "commit-tree", tree, "-p", first, "-p", second, "-m", "essai")[1].strip()

    def changes(self, main: str, merged_tree: str) -> tuple[Change, ...]:
        """Ce que la fusion changera dans ``main``, et non ce que la branche dit avoir changé."""
        output = self._run("diff", "--name-status", "--no-renames", "-z", f"{main}^{{tree}}", merged_tree)[1]
        parts = output.split("\0")[:-1]
        return tuple(Change(status, path) for status, path in zip(parts[::2], parts[1::2], strict=True))

    def only_main_was_merged(self, approved: str, head: str, main: str) -> bool:
        """Vrai si, depuis l'approbation, la branche n'a reçu que ``main``, sans une ligne de plus.

        Chaque commit ajouté doit être une fusion dont le second parent est dans ``main`` et dont le contenu est
        exactement celui que git produit seul. Un conflit résolu à la main échoue donc ici.
        """
        current = head
        for _ in range(MAX_UPDATES):
            if current == approved:
                return True
            parents = self._run("rev-list", "--parents", "-n", "1", current)[1].split()[1:]
            if len(parents) != 2 or not self.is_ancestor(parents[1], main):
                return False
            if self.merged_tree(parents[0], parents[1]) != self._tree(current):
                return False
            current = parents[0]
        return False

    def recent_main(self, limit: int) -> tuple[str, ...]:
        output = self._run("rev-list", "--first-parent", f"--max-count={limit}", MAIN_REF)[1]
        return tuple(output.split())
