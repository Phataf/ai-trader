"""Une passe de la file : juger chaque PR de la liste, puis faire au plus une action à la fois, dans l'ordre."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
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
# Aucune action dans les minutes qui précèdent un gel : un envoi commencé a le temps de finir avant.
FREEZE_LEAD: Final = timedelta(minutes=5)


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
    contained: tuple[Pull, ...] = ()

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

    def _may_act(self) -> bool:
        return self._execute and self._approval.is_open(self._clock(), FREEZE_LEAD)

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
        # Lu sur GitHub, et non noté après l'envoi : une fusion que le journal a manquée y paraîtra plus tard.
        self._journal.announce(
            [
                Notice(f"PR {assessment.pull.number} fusionnée", f"merged|{assessment.pull.number}")
                for assessment in assessments
                if assessment.verdict is Verdict.MERGED
            ],
            mention=False,
        )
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
        doubt = self._doubt_on_main(view.required)
        if doubt:
            reason = f"{doubt}. La file s'arrête."
            self._say(reason)
            self._journal.announce([Notice(reason, f"main|{doubt}")])
            return None
        return view

    def _doubt_on_main(self, required: frozenset[RequiredCheck]) -> str:
        """Vide si le dernier résultat connu de main est vert. Un contrôle en cours renvoie au commit précédent."""
        for commit in self._repository.recent_main(MAIN_HISTORY):
            state, names = evaluate_checks(required, self._hub.check_runs(commit))
            if state is Checks.RED:
                return f"main est rouge au commit {commit[:12]} ({', '.join(names)})"
            if state is Checks.GREEN:
                return ""
            if state is Checks.MISSING and self._is_late(commit):
                return f"contrôles jamais lancés sur main au commit {commit[:12]} ({', '.join(names)})"
        return f"aucun résultat complet sur les {MAIN_HISTORY} derniers commits de main"

    def _is_late(self, commit: str) -> bool:
        return self._clock() - self._repository.committed_at(commit) > CHECKS_START_DELAY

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
        if self._journal.remembers(f"refused|{entry.number}"):
            return "refusée par GitHub, une nouvelle liste est nécessaire"
        return ""

    def _assess_content(self, entry: Entry, pull: Pull, view: View) -> Assessment:
        dependence = self._assess_shared_work(entry, pull, view)
        if dependence is not None:
            return dependence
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
        assessment = self._assess_checks(pull, view, ", ".join(sorted(owner_only_areas(changes))))
        inside = tuple(view.pulls[number] for number in sorted(entry.includes) if number in view.pulls)
        return replace(assessment, contained=inside)

    def _assess_shared_work(self, entry: Entry, pull: Pull, view: View) -> Assessment | None:
        """Une PR contenue dans une autre est fusionnée avec elle : elle doit être annoncée et prête, elle aussi."""
        others = {
            number: self._repository.commit(self._repository.pull_ref(number))
            for number in view.pulls
            if number != pull.number
        }
        shared = self._repository.shared_work(pull.head, others, view.main)
        # Une PR que la liste place après celle-ci (« apres ») a repris ses commits : ils sont bien à celle-ci.
        built_on_it = {listed.number for listed in self._approval.entries if entry.number in listed.after}
        partial = shared.partial - built_on_it
        undeclared = shared.whole - entry.includes
        previous = self._approval.entries[: self._approval.entries.index(entry)]
        earlier = {number for listed in previous for number in {listed.number} | listed.includes}
        if (partial or undeclared) and partial | undeclared <= earlier:
            return Assessment(pull, Verdict.HELD, f"PR {_numbers(partial | undeclared)}")
        if partial:
            reason = f"partage des commits avec la PR {_numbers(partial)}, sans contenir sa version actuelle"
            return Assessment(pull, Verdict.BLOCKED, reason)
        if undeclared:
            return Assessment(pull, Verdict.BLOCKED, f"contient la PR {_numbers(undeclared)}, non déclarée")
        absent = {number for number in entry.includes - shared.whole if not self._is_merged(number, view)}
        if absent:
            return Assessment(pull, Verdict.BLOCKED, f"ne contient pas la PR {_numbers(absent)}, déclarée incluse")
        inside = [view.pulls[number] for number in shared.whole]
        unready = {other.number for other in inside if other.draft or other.base != MAIN}
        if unready:
            return Assessment(
                pull, Verdict.BLOCKED, f"contient la PR {_numbers(unready)}, en brouillon ou hors de main"
            )
        return None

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
            verdict = Verdict.BLOCKED if self._is_late(pull.head) else Verdict.WAITING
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
        if any(self._hub.pull(pull.number) != pull for pull in (target.pull, *target.contained)):
            return False
        # Dernière lecture avant l'envoi : l'heure.
        if not self._may_act():
            self._say(f"Rien n'est fait : la prochaine action serait la PR {number}, {target.verdict}.")
            return False
        if target.verdict is Verdict.UPDATE:
            accepted = self._hub.update_branch(number, head)
        else:
            accepted = self._hub.merge(number, head)
        return target.verdict is Verdict.READY if accepted else self._refused(target)

    def _refused(self, target: Assessment) -> bool | None:
        """Un mouvement de main ou de la branche se rejoue. Tout autre refus n'est retenu qu'à la deuxième passe."""
        number = target.pull.number
        before = self._repository.commit(MAIN_REF)
        self._repository.fetch([number])
        if self._repository.commit(MAIN_REF) != before or self._hub.pull(number) != target.pull:
            return False
        what = "la mise à jour" if target.verdict is Verdict.UPDATE else "la fusion"
        first = Notice(
            f"PR {number} : GitHub refuse {what}, nouvel essai à la prochaine passe",
            f"refused once|{number}|{target.pull.head}|{what}",
        )
        if not self._journal.remembers(first.memory):
            self._journal.announce([first], mention=False)
            return False
        self._journal.announce(
            [Notice(f"PR {number} : GitHub refuse {what} deux fois. À vérifier sur la PR.", f"refused|{number}")]
        )
        return None
