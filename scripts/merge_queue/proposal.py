"""Lignes d'une liste à relire : chaque PR, ce qu'elle touche et ce qui la bloquerait."""

from __future__ import annotations

from argparse import Namespace
from collections.abc import Collection

from scripts.merge_queue.approval import LEAVE_DRAFT
from scripts.merge_queue.github_api import Hub, Pull
from scripts.merge_queue.policy import (
    ADOPTABLE,
    Change,
    Checks,
    RequiredCheck,
    broken_preparation,
    evaluate_checks,
    owner_only_areas,
    red_runs,
    required_labels,
)
from scripts.merge_queue.repository import MAIN_REF, Repository, Shared


def _joined(values: Collection[int] | Collection[str]) -> str:
    return ",".join(str(value) for value in sorted(values))


class Proposal:
    def __init__(self, hub: Hub, git: Repository, required: frozenset[RequiredCheck], options: Namespace) -> None:
        self._hub = hub
        self._git = git
        self._required = required
        self._options = options
        self._pulls = {pull.number: pull for pull in hub.open_pulls() if pull.same_repository}
        git.fetch(self._pulls)
        self._main = git.commit(MAIN_REF)
        self._covered: set[int] = set()
        # main tel qu'il serait une fois fusionnées les PR qui précèdent dans la liste.
        self._ahead = self._main

    def lines(self) -> list[str]:
        return [line for number in self._options.numbers for line in self._lines(number)]

    def _lines(self, number: int) -> list[str]:
        """Ligne d'une PR, précédée de ce qu'il faut savoir."""
        pull = self._pulls.get(number)
        if pull is None:
            return [f"# {number} : pas de PR ouverte"]
        if number in self._covered:
            return [f"# {number} : déjà dans une ligne précédente"]
        tree = self._git.merged_tree(self._main, pull.head)
        if tree is None:
            return [f"# {number} : conflit avec main"]
        changes = self._git.changes(self._main, tree)
        others = {other.number: other.head for other in self._pulls.values() if other != pull}
        shared = self._git.shared_work(pull.head, others, self._main)
        after = (shared.whole | shared.partial) & self._covered
        inside = shared.whole - after
        self._covered |= {number} | inside
        adopts = owner_only_areas(changes) & ADOPTABLE if number in self._options.adopt else frozenset()
        fields = {
            "tete": pull.head,
            "inclut": _joined(inside),
            "apres": _joined(after),
            "brouillon": LEAVE_DRAFT if pull.draft and number in self._options.ready else "",
            "adopte": _joined(adopts),
            "sensible": _joined(required_labels(changes)),
        }
        line = " ".join([str(number), *(f"{key}={value}" for key, value in fields.items() if value)])
        blocking = self._blocking_notes(pull, shared, inside)
        reserved = self._reserved_notes(changes, adopts)
        if not blocking and owner_only_areas(changes) <= adopts:
            blocking = self._stack(pull)
        notes = blocking + self._check_notes(pull) + reserved
        return [*(f"# {number} : {note}" for note in notes), line]

    def _blocking_notes(self, pull: Pull, shared: Shared, inside: Collection[int]) -> list[str]:
        notes = []
        if pull.draft and pull.number not in self._options.ready:
            notes.append("bloquée, en brouillon : --ready autorise la file à l'en sortir")
        notes += [
            f"bloquée, contient la PR {other}, en brouillon : à lister avant"
            for other in sorted(inside)
            if self._pulls[other].draft
        ]
        notes += [
            f"bloquée, partage des commits avec la PR {other}, à mettre à jour ou à placer ensuite"
            for other in sorted(shared.partial - set(self._options.numbers))
        ]
        return notes

    def _stack(self, pull: Pull) -> list[str]:
        ahead = self._git.trial_merge(self._ahead, pull.head)
        if ahead is None:
            return ["conflit attendu avec une PR placée avant elle : elle sera suspendue"]
        self._ahead = ahead
        return []

    def _check_notes(self, pull: Pull) -> list[str]:
        runs = self._hub.check_runs(pull.head)
        state, names = evaluate_checks(self._required, runs)
        if state is not Checks.RED:
            return []
        broken = broken_preparation(red_runs(self._required, runs), self._hub.failure)
        outcome = "à corriger par le chantier" if broken is None else "panne de préparation, la file la relancera"
        return [f"contrôle rouge, {outcome} : {', '.join(names)}"]

    @staticmethod
    def _reserved_notes(changes: Collection[Change], adopts: Collection[str]) -> list[str]:
        """Approuver la liste vaut adoption de ces textes : ils sont donc nommés un par un."""
        notes = [
            f"adoption par la liste : {change.path}" for change in changes if owner_only_areas([change]) & set(adopts)
        ]
        areas = owner_only_areas(changes) - set(adopts)
        return notes + ([f"à fusionner par le propriétaire : {_joined(areas)}"] if areas else [])
