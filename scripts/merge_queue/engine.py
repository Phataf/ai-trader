"""Une passe de la file : juger chaque PR de la liste, puis faire au plus une action à la fois, dans l'ordre."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Final

from scripts.merge_queue.approval import Approval, Entry
from scripts.merge_queue.github_api import GitHubError, Hub, Pull, Reply
from scripts.merge_queue.journal import Journal, Notice
from scripts.merge_queue.policy import (
    CheckRun,
    Checks,
    RequiredCheck,
    Rule,
    broken_preparation,
    evaluate_checks,
    owner_only_areas,
    protection_gaps,
    red_runs,
    required_checks,
    required_labels,
)
from scripts.merge_queue.repository import MAIN_REF, Repository

MAIN: Final = "main"
CHECKS_START_DELAY: Final = timedelta(minutes=60)
# Trois fois la plus longue CI observée : au-delà, la file n'attend plus et passe à la suite.
CHECKS_RUN_LIMIT: Final = timedelta(hours=3)
MAIN_HISTORY: Final = 10
# Aucune action dans les minutes qui précèdent un gel : un envoi commencé a le temps de finir avant.
FREEZE_LEAD: Final = timedelta(minutes=5)


class Verdict(StrEnum):
    MERGED = "fusionnée"
    BLOCKED = "bloquée"
    HELD = "attend une autre PR"
    UPDATE = "à mettre à jour"
    RERUN = "contrôles à relancer"
    WAITING = "contrôles en cours"
    DRAFT = "à sortir du brouillon"
    READY = "prête à fusionner"
    OWNER = "prête, fusion par le propriétaire"


ACTIONABLE: Final = frozenset(Verdict) - {Verdict.MERGED, Verdict.BLOCKED, Verdict.HELD}
# Étapes possibles pour une PR dans une même passe : sortie du brouillon, puis fusion.
STEPS_BY_PULL: Final = 2


@dataclass(frozen=True, slots=True)
class Assessment:
    pull: Pull
    verdict: Verdict
    reason: str = ""
    owner_only: bool = False
    contained: tuple[Pull, ...] = ()
    runs: frozenset[int] = frozenset()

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


def _adoption(entry: Entry) -> str:
    return f", adoption par la liste : {', '.join(sorted(entry.adopts))}" if entry.adopts else ""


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
        for _ in range(STEPS_BY_PULL * len(self._approval.entries) + 1):
            if not self._step():
                return

    def _step(self) -> bool:
        """Vrai si l'état vient de changer et que la suite peut être traitée tout de suite."""
        view = self._look()
        if view is None:
            return False
        assessments = [self._assess(entry, view) for entry in self._approval.entries]
        for assessment in assessments:
            self._say(assessment.line())
        # Lu sur GitHub, et non noté après l'envoi : une fusion que le journal a manquée y paraîtra plus tard.
        self._journal.announce(
            [
                Notice(f"PR {entry.number} fusionnée{_adoption(entry)}", f"merged|{entry.number}")
                for entry, assessment in zip(self._approval.entries, assessments, strict=True)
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
        targets.sort(key=lambda assessment: assessment.owner_only)
        if not targets or targets[0].verdict is Verdict.OWNER:
            self._announce_summary(assessments)
            return False
        for target in targets:
            if target.verdict in {Verdict.WAITING, Verdict.OWNER}:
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
            runs = self._hub.check_runs(commit)
            state, names = evaluate_checks(required, runs)
            if state is Checks.RED:
                broken = broken_preparation(red_runs(required, runs), self._hub.failure)
                reply = Reply(False) if broken is None else self._relaunch("main", broken)
                if reply.done:
                    continue
                refusal = f", relance refusée : {reply.reason}" if reply.reason else ""
                return f"main est rouge au commit {commit[:12]} ({', '.join(names)}{refusal})"
            if state is Checks.GREEN:
                return ""
            if state is Checks.MISSING and self._is_late(commit):
                return f"contrôles jamais lancés sur main au commit {commit[:12]} ({', '.join(names)})"
        return f"aucun résultat complet sur les {MAIN_HISTORY} derniers commits de main"

    def _relaunch(self, what: str, runs: frozenset[int]) -> Reply:
        """Relance les tâches en échec. Le résultat devra être vert, comme tout autre."""
        for run in sorted(runs):
            if not self._may_act():
                self._say(f"Rien n'est fait : les contrôles de {what} seraient relancés (panne de préparation).")
                return Reply(True)
            reply = self._hub.rerun_failed_jobs(run)
            if not reply.done:
                return reply
            line = f"contrôles de {what} relancés : panne de GitHub Actions avant le code du projet"
            self._journal.announce([Notice(line, f"rerun|{run}|{self._clock():%Y-%m-%dT%H:%M}")], mention=False)
        return Reply(True)

    def _is_late(self, commit: str) -> bool:
        return self._clock() - self._repository.committed_at(commit) > CHECKS_START_DELAY

    # Jugement ----------------------------------------------------------------------------------------------------

    def _assess(self, entry: Entry, view: View) -> Assessment:
        pull = view.pulls.get(entry.number)
        if pull is None or pull.draft:
            # La liste des PR ouvertes de GitHub peut être en retard sur une sortie du brouillon ou une fusion.
            pull = self._hub.pull(entry.number)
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
            return "fermée sans fusion, ou introuvable"
        if not pull.same_repository or pull.base != MAIN:
            return "ne vise pas main depuis ce dépôt"
        if pull.draft and not entry.leave_draft:
            return "brouillon, sortie non autorisée par la liste"
        if pull.draft and self._journal.remembers(f"ready|{entry.number}"):
            return "remise en brouillon après sa sortie, une nouvelle liste est nécessaire"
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
        reserved = owner_only_areas(changes) - entry.adopts
        assessment = self._assess_checks(pull, view, ", ".join(sorted(reserved)))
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
        runs = self._hub.check_runs(pull.head)
        state, names = evaluate_checks(view.required, runs)
        listed = ", ".join(names)
        broken = broken_preparation(red_runs(view.required, runs), self._hub.failure)
        if broken is None:
            verdict, reason = Verdict.BLOCKED, f"contrôle rouge : {listed}"
        elif not self._repository.is_ancestor(view.main, pull.head):
            verdict, reason = Verdict.UPDATE, ""
        elif state is Checks.RED:
            verdict, reason = Verdict.RERUN if broken else Verdict.WAITING, f"panne de préparation : {listed}"
        elif state is Checks.MISSING:
            verdict = Verdict.BLOCKED if self._is_late(pull.head) else Verdict.WAITING
            reason = f"contrôle jamais lancé : {listed}"
        elif state is Checks.PENDING:
            verdict, reason = self._judge_running(runs, listed)
        elif pull.draft:
            verdict, reason = Verdict.DRAFT, owner_areas
        else:
            verdict, reason = Verdict.OWNER if owner_areas else Verdict.READY, owner_areas
        return Assessment(pull, verdict, reason, bool(owner_areas), runs=broken or frozenset())

    def _judge_running(self, runs: Sequence[CheckRun], listed: str) -> tuple[Verdict, str]:
        """Un contrôle qui ne finit pas suspend la PR, sans retenir les suivantes. S'il finit, elle est rejugée."""
        now = self._clock()
        started = max((run.started_at for run in runs if run.started_at), default=now)
        if now - started > CHECKS_RUN_LIMIT:
            hours = CHECKS_RUN_LIMIT // timedelta(hours=1)
            return Verdict.BLOCKED, f"contrôle sans résultat après {hours} heures : {listed}"
        return Verdict.WAITING, listed

    # Actions -----------------------------------------------------------------------------------------------------

    def _announce_summary(self, assessments: Sequence[Assessment]) -> None:
        """Plus rien ne peut avancer sans une personne : dit où en est chaque PR, une fois par situation."""
        groups = {
            "fusionnées": {Verdict.MERGED},
            "suspendues": {Verdict.BLOCKED},
            "en attente d'une autre": {Verdict.HELD},
            "à fusionner par vous": {Verdict.OWNER},
            "à fusionner par vous ensuite": ACTIONABLE - {Verdict.OWNER},
        }
        parts = []
        for name, verdicts in groups.items():
            numbers = [str(assessment.pull.number) for assessment in assessments if assessment.verdict in verdicts]
            parts += [f"{name} : {', '.join(numbers)}"] if numbers else []
        text = f"bilan, plus rien n'avance sans vous. {' ; '.join(parts)}"
        self._journal.announce([Notice(text, f"summary|{text}")])

    def _act(self, target: Assessment) -> bool | None:
        """``True`` : l'état a changé, relire tout. ``False`` : la passe s'arrête là. ``None`` : à la suivante."""
        if any(self._hub.pull(pull.number) != pull for pull in (target.pull, *target.contained)):
            return False
        # Dernière lecture avant l'envoi : l'heure.
        if not self._may_act():
            self._say(f"Rien n'est fait : la prochaine action serait la PR {target.pull.number}, {target.verdict}.")
            return False
        if target.verdict is Verdict.RERUN:
            reply = self._relaunch(f"la PR {target.pull.number}", target.runs)
            return False if reply.done else self._refused(target, reply.reason)
        try:
            reply = self._send(target)
        except GitHubError as error:
            # Issue inconnue : ``_refused`` relit l'état réel avant toute autre décision.
            reply = Reply(False, str(error))
        if not reply.done:
            return self._refused(target, reply.reason)
        if target.verdict is Verdict.DRAFT:
            number = target.pull.number
            self._journal.announce([Notice(f"PR {number} sortie du brouillon", f"ready|{number}")], mention=False)
        return target.verdict is not Verdict.UPDATE

    def _send(self, target: Assessment) -> Reply:
        number, head = target.pull.number, target.pull.head
        if target.verdict is Verdict.UPDATE:
            return self._hub.update_branch(number, head)
        if target.verdict is Verdict.DRAFT:
            return self._hub.mark_ready(target.pull)
        return self._hub.merge(number, head)

    def _refused(self, target: Assessment, reason: str) -> bool | None:
        """Un mouvement de main ou de la branche se rejoue. Tout autre refus n'est retenu qu'à la deuxième passe."""
        number = target.pull.number
        before = self._repository.commit(MAIN_REF)
        self._repository.fetch([number])
        if self._repository.commit(MAIN_REF) != before or self._hub.pull(number) != target.pull:
            return False
        what = {
            Verdict.UPDATE: "la mise à jour",
            Verdict.RERUN: "la relance des contrôles",
            Verdict.DRAFT: "la sortie du brouillon",
        }.get(target.verdict, "la fusion")
        detail = f" ({reason})" if reason else ""
        first = Notice(
            f"PR {number} : GitHub refuse {what}{detail}, nouvel essai à la prochaine passe",
            f"refused once|{number}|{target.pull.head}|{what}",
        )
        if not self._journal.remembers(first.memory):
            self._journal.announce([first], mention=False)
            return False
        self._journal.announce(
            [Notice(f"PR {number} suspendue : GitHub refuse {what} deux fois{detail}", f"refused|{number}")]
        )
        return None
