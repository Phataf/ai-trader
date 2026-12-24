"""Une passe de la file : juger chaque PR de la liste, puis faire au plus une action à la fois, dans l'ordre."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Final

from scripts.merge_queue.approval import Approval, Entry
from scripts.merge_queue.github_api import Hub, Pull
from scripts.merge_queue.journal import Journal, Notice
from scripts.merge_queue.policy import (
    Checks,
    RequiredCheck,
    Rule,
    evaluate_checks,
    owner_only_areas,
    protection_gaps,
    required_checks,
    required_labels,
)
from scripts.merge_queue.repository import MAIN_REF, Repository

MAIN: Final = "main"
CHECKS_START_DELAY: Final = timedelta(minutes=60)
MAIN_HISTORY: Final = 10


class Verdict(StrEnum):
    MERGED = "fusionnée"
    BLOCKED = "bloquée"
    HELD = "attend une autre PR"
    UPDATE = "à mettre à jour"
    WAITING = "contrôles en cours"
    READY = "prête à fusionner"
    OWNER = "prête, fusion par le propriétaire"


ACTIONABLE: Final = frozenset({Verdict.UPDATE, Verdict.WAITING, Verdict.READY, Verdict.OWNER})


@dataclass(frozen=True, slots=True)
class Assessment:
    pull: Pull
    verdict: Verdict
    reason: str = ""
    owner_only: bool = False

    def line(self) -> str:
        return f"PR {self.pull.number} : {self.verdict}" + (f" ({self.reason})" if self.reason else "")


@dataclass(frozen=True, slots=True)
class View:
    """Photo de GitHub et de git au début d'une étape."""

    main: str
    pulls: Mapping[int, Pull]
    required: frozenset[RequiredCheck]


def _numbers(numbers: Sequence[int] | set[int] | frozenset[int]) -> str:
    return ", ".join(str(number) for number in sorted(numbers))


class Queue:
    def __init__(
        self,
        *,
        hub: Hub,
        repository: Repository,
        approval: Approval,
        expected_rules: Sequence[Rule],
        clock: Callable[[], datetime],
        owner: str,
        execute: bool = False,
        say: Callable[[str], None] = print,
    ) -> None:
        self._hub = hub
        self._repository = repository
        self._approval = approval
        self._expected_rules = expected_rules
        self._clock = clock
        self._execute = execute
        self._say = say
        self._journal = Journal(hub, owner, approval.digest, self._may_write)

    # Passe -------------------------------------------------------------------------------------------------------

    def _may_write(self) -> bool:
        """Relu avant chaque écriture : un gel ou la fin de la liste peut survenir pendant la passe."""
        return self._execute and self._approval.is_open(self._clock())

    def run(self) -> None:
        listed = _numbers([entry.number for entry in self._approval.entries])
        self._say(f"Liste {self._approval.digest[:12]}, PR {listed}")
        self._journal.announce([Notice(f"liste reçue, PR {listed}", "received")], mention=False)
        for _ in range(len(self._approval.entries) + 1):
            if not self._step():
                return

    def _step(self) -> bool:
        """Vrai si une PR vient d'être fusionnée : la suivante est traitée tout de suite."""
        view = self._look()
        if view is None:
            return False
        assessments = [self._assess(entry, view) for entry in self._approval.entries]
        for assessment in assessments:
            self._say(assessment.line())
        self._journal.announce(
            [
                Notice(assessment.line(), f"blocked|{assessment.pull.number}|{assessment.reason}")
                for assessment in assessments
                if assessment.verdict is Verdict.BLOCKED
            ]
        )
        if all(assessment.verdict is Verdict.MERGED for assessment in assessments):
            self._journal.announce([Notice("toutes les PR de la liste sont fusionnées", "finished")])
            return False
        # Les PR réservées au propriétaire passent en dernier : elles n'arrêtent pas les autres en attendant son geste.
        targets = [assessment for assessment in assessments if assessment.verdict in ACTIONABLE]
        for target in sorted(targets, key=lambda assessment: assessment.owner_only):
            if target.verdict in {Verdict.WAITING, Verdict.OWNER}:
                self._announce_owner_turn(target)
                return False
            done = self._act(target)
            if done is not None:
                return done
        return False

    def _look(self) -> View | None:
        pulls = {pull.number: pull for pull in self._hub.open_pulls() if pull.same_repository}
        self._repository.fetch(pulls)
        rules = self._hub.main_rules()
        gaps = protection_gaps(rules, self._expected_rules)
        if gaps:
            reason = f"protections de main affaiblies : {', '.join(gaps)}. La file s'arrête."
            self._say(reason)
            self._journal.announce([Notice(reason, f"protections|{gaps}")])
            return None
        view = View(self._repository.commit(MAIN_REF), pulls, required_checks(rules))
        red = self._red_main(view.required)
        if red is not None:
            commit, names = red
            reason = f"main est rouge au commit {commit[:12]} ({', '.join(names)}). La file s'arrête."
            self._say(reason)
            self._journal.announce([Notice(reason, f"main|{commit}")])
            return None
        return view

    def _red_main(self, required: frozenset[RequiredCheck]) -> tuple[str, tuple[str, ...]] | None:
        """Dernier résultat connu de main. Un contrôle en cours renvoie au commit précédent."""
        for commit in self._repository.recent_main(MAIN_HISTORY):
            state, names = evaluate_checks(required, self._hub.check_runs(commit))
            if state is Checks.RED:
                return commit, names
            if state is Checks.GREEN:
                return None
        return None

    # Jugement ----------------------------------------------------------------------------------------------------

    def _assess(self, entry: Entry, view: View) -> Assessment:
        pull = view.pulls.get(entry.number) or self._hub.pull(entry.number)
        if pull.merged:
            return Assessment(pull, Verdict.MERGED)
        reason = self._not_mergeable_as_is(pull, entry)
        if reason:
            return Assessment(pull, Verdict.BLOCKED, reason)
        if self._repository.commit(self._repository.pull_ref(pull.number)) != pull.head:
            return Assessment(pull, Verdict.WAITING, "la branche vient de bouger")
        if not self._repository.only_main_was_merged(entry.head, pull.head, view.main):
            return Assessment(pull, Verdict.BLOCKED, "modifiée depuis votre approbation")
        return self._assess_content(entry, pull, view)

    def _not_mergeable_as_is(self, pull: Pull, entry: Entry) -> str:
        if not pull.is_open:
            return "fermée sans fusion"
        if not pull.same_repository or pull.base != MAIN:
            return "ne vise pas main depuis ce dépôt"
        if pull.draft:
            return "brouillon"
        if self._execute and self._journal.remembers(f"refused|{entry.number}"):
            return "refusée par GitHub, une nouvelle liste est nécessaire"
        return ""

    def _assess_content(self, entry: Entry, pull: Pull, view: View) -> Assessment:
        contained = self._contained(entry, pull, view)
        if contained is not None:
            return contained
        tree = self._repository.merged_tree(view.main, pull.head)
        if tree is None:
            return Assessment(pull, Verdict.BLOCKED, "conflit avec main, à résoudre par le chantier")
        changes = self._repository.changes(view.main, tree)
        unnamed = required_labels(changes) - entry.labels
        if unnamed:
            reason = f"touche {', '.join(sorted(unnamed))}, à nommer dans la liste"
            return Assessment(pull, Verdict.BLOCKED, reason)
        waiting_for = {number for number in entry.after if not self._is_merged(number, view)}
        if waiting_for:
            return Assessment(pull, Verdict.HELD, f"PR {_numbers(waiting_for)}")
        return self._assess_checks(pull, view, ", ".join(sorted(owner_only_areas(changes))))

    def _contained(self, entry: Entry, pull: Pull, view: View) -> Assessment | None:
        """Une PR contenue dans une autre est fusionnée avec elle : elle doit être annoncée et prête, elle aussi."""
        inside = {
            other.number: other
            for other in view.pulls.values()
            if other.number != pull.number and self._is_inside(other.number, pull.head, view.main)
        }
        undeclared = inside.keys() - entry.includes
        earlier = {listed.number for listed in self._approval.entries[: self._approval.entries.index(entry)]}
        if undeclared and undeclared <= earlier:
            return Assessment(pull, Verdict.HELD, f"PR {_numbers(undeclared)}")
        if undeclared:
            return Assessment(pull, Verdict.BLOCKED, f"contient la PR {_numbers(undeclared)}, non déclarée")
        absent = {number for number in entry.includes - inside.keys() if not self._is_merged(number, view)}
        if absent:
            return Assessment(pull, Verdict.BLOCKED, f"ne contient pas la PR {_numbers(absent)}, déclarée incluse")
        unready = {other.number for other in inside.values() if other.draft or other.base != MAIN}
        if unready:
            return Assessment(
                pull, Verdict.BLOCKED, f"contient la PR {_numbers(unready)}, en brouillon ou hors de main"
            )
        return None

    def _is_inside(self, number: int, head: str, main: str) -> bool:
        other = self._repository.commit(self._repository.pull_ref(number))
        return self._repository.is_ancestor(other, head) and not self._repository.is_ancestor(other, main)

    def _is_merged(self, number: int, view: View) -> bool:
        return number not in view.pulls and self._hub.pull(number).merged

    def _assess_checks(self, pull: Pull, view: View, owner_areas: str) -> Assessment:
        reserved = bool(owner_areas)
        state, names = evaluate_checks(view.required, self._hub.check_runs(pull.head))
        listed = ", ".join(names)
        if state is Checks.RED:
            return Assessment(pull, Verdict.BLOCKED, f"contrôle rouge : {listed}", reserved)
        if not self._repository.is_ancestor(view.main, pull.head):
            return Assessment(pull, Verdict.UPDATE, "", reserved)
        if state is Checks.MISSING:
            late = self._clock() - self._repository.committed_at(pull.head) > CHECKS_START_DELAY
            verdict = Verdict.BLOCKED if late else Verdict.WAITING
            return Assessment(pull, verdict, f"contrôle jamais lancé : {listed}", reserved)
        if state is Checks.PENDING:
            return Assessment(pull, Verdict.WAITING, listed, reserved)
        return Assessment(pull, Verdict.OWNER if reserved else Verdict.READY, owner_areas, reserved)

    # Actions -----------------------------------------------------------------------------------------------------

    def _announce_owner_turn(self, target: Assessment) -> None:
        if target.verdict is Verdict.OWNER:
            self._journal.announce([Notice(target.line(), f"owner|{target.pull.number}|{target.pull.head}")])

    def _act(self, target: Assessment) -> bool | None:
        """``True`` : fusionnée. ``False`` : la passe s'arrête là. ``None`` : refus durable, à la suivante."""
        number, head = target.pull.number, target.pull.head
        if not self._may_write():
            self._say(f"Rien n'est fait : la prochaine action serait la PR {number}, {target.verdict}.")
            return False
        if self._hub.pull(number) != target.pull:
            return False
        if target.verdict is Verdict.UPDATE:
            accepted = self._hub.update_branch(number, head)
        else:
            accepted = self._hub.merge(number, head)
        if accepted and target.verdict is Verdict.UPDATE:
            self._say(f"PR {number} : mise à jour demandée")
            return False
        if accepted:
            self._journal.announce(
                [Notice(f"PR {number} fusionnée au commit {head[:12]}", f"merged|{number}")], mention=False
            )
            return True
        return self._refused(target)

    def _refused(self, target: Assessment) -> bool | None:
        """Un refus dû à un mouvement de main ou de la branche se rejoue ; tout autre demande une nouvelle liste."""
        number = target.pull.number
        before = self._repository.commit(MAIN_REF)
        self._repository.fetch([number])
        if self._repository.commit(MAIN_REF) != before or self._hub.pull(number) != target.pull:
            return False
        what = "la mise à jour" if target.verdict is Verdict.UPDATE else "la fusion"
        self._journal.announce(
            [Notice(f"PR {number} : GitHub refuse {what}. À vérifier sur la PR.", f"refused|{number}")]
        )
        return None
