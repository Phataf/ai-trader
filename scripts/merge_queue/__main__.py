"""Ligne de commande : ``python -m scripts.merge_queue pass`` (GitHub Actions) ou ``propose`` (préparer une liste)."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from scripts.merge_queue.approval import HEADER, ApprovalError, digest, parse_approval
from scripts.merge_queue.engine import Queue
from scripts.merge_queue.github_api import GitHub, Pull
from scripts.merge_queue.journal import Journal, Notice
from scripts.merge_queue.policy import owner_only_areas, required_labels
from scripts.merge_queue.repository import MAIN_REF, Repository

ROOT: Final = Path(__file__).resolve().parents[2]
DAYS: Final = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
EXPECTED_RULES: Final = ROOT / "ops" / "github" / "ruleset-main.json"


def expected_rules() -> Sequence[Any]:
    rules: Sequence[Any] = json.loads(EXPECTED_RULES.read_text(encoding="utf-8"))["rules"]
    return rules


def _now() -> datetime:
    return datetime.now(UTC)


def _hub(*, writable: bool) -> GitHub:
    journal = os.environ.get("JOURNAL", "")
    author = os.environ.get("APP_SLUG", "")
    if writable and not (journal.isdecimal() and author):
        raise SystemExit("JOURNAL (numéro du ticket) et APP_SLUG sont nécessaires : sans journal, la file n'agit pas.")
    return GitHub(
        os.environ["GITHUB_REPOSITORY"],
        os.environ.get("GH_TOKEN"),
        writable=writable,
        journal_issue=int(journal) if journal.isdecimal() else None,
        journal_author=f"{author}[bot]",
    )


def _report_unusable(text: str, line: str, memory: str) -> None:
    """Liste illisible ou expirée : seul le journal est écrit, une fois, et rien n'est fusionné."""
    print(line)
    if _unfrozen():
        owner = os.environ["GITHUB_REPOSITORY"].split("/", 1)[0]
        Journal(_hub(writable=True), owner, digest(text), lambda: True).announce([Notice(line, memory)])


def _silent(_line: str) -> None:
    """File ouverte : voir ``run_pass``."""


def _unfrozen() -> bool:
    """Seule la valeur exacte « non » ouvre la file : absente ou mal écrite, elle vaut gel."""
    return os.environ.get("GEL", "") == "non"


def run_pass() -> int:
    text = os.environ.get("LISTE_FUSIONS", "")
    if not text.strip():
        print("Aucune liste approuvée : rien à faire.")
        return 0
    try:
        approval = parse_approval(text)
    except ApprovalError as error:
        _report_unusable(text, f"liste refusée : {error}", "unreadable")
        return 0
    now = _now()
    if now >= approval.validity.end:
        _report_unusable(text, "la liste a expiré : plus aucune fusion sans nouvelle liste", "expired")
        return 0
    # Ces journaux sont publics et datés. File ouverte, ils ne disent donc rien de plus pendant un gel de la liste
    # qu'en dehors : le ticket dit ce qui a été fait. Le détail ne s'affiche qu'en lecture seule, avec GEL.
    unfrozen = _unfrozen()
    execute = unfrozen and approval.is_open(now)
    Queue(
        hub=_hub(writable=execute),
        repository=Repository(ROOT),
        approval=approval,
        expected_rules=expected_rules(),
        clock=_now,
        owner=os.environ["GITHUB_REPOSITORY"].split("/", 1)[0],
        execute=execute,
        say=_silent if unfrozen else print,
    ).run()
    print("Passe terminée." if unfrozen else "Lecture seule (GEL) : rien n'a été écrit.")
    return 0


def _proposed_lines(
    number: int, pulls: Mapping[int, Pull], git: Repository, main: str, *, listed: Collection[int], covered: set[int]
) -> list[str]:
    """Ligne d'une PR, précédée de ce qu'il faut savoir. ``covered`` : PR des lignes précédentes, celle-ci ajoutée."""
    pull = pulls.get(number)
    if pull is None:
        return [f"# {number} : pas de PR ouverte"]
    if number in covered:
        return [f"# {number} : déjà dans une ligne précédente"]
    tree = git.merged_tree(main, pull.head)
    if tree is None:
        return [f"# {number} : conflit avec main"]
    changes = git.changes(main, tree)
    shared = git.shared_work(pull.head, {other.number: other.head for other in pulls.values() if other != pull}, main)
    after = (shared.whole | shared.partial) & covered
    inside = shared.whole - after
    covered |= {number} | inside
    notes = ["brouillon"] if pull.draft else []
    notes += [
        f"bloquée, partage des commits avec la PR {other}, à mettre à jour ou à placer ensuite"
        for other in sorted(shared.partial - set(listed))
    ]
    areas = owner_only_areas(changes)
    notes += [f"fusion par le propriétaire : {_joined(areas)}"] if areas else []
    fields = {"tete": pull.head, "inclut": _joined(inside), "apres": _joined(after)}
    fields["sensible"] = _joined(required_labels(changes))
    line = " ".join([str(number), *(f"{key}={value}" for key, value in fields.items() if value)])
    return [*([f"# {number} : {' ; '.join(notes)}"] if notes else []), line]


def _joined(values: Collection[int] | Collection[str]) -> str:
    return ",".join(str(value) for value in sorted(values))


def propose(options: argparse.Namespace) -> int:
    """Écrit une liste à relire : empreintes et catégories sont lues sur GitHub, jamais recopiées à la main."""
    git = Repository(ROOT)
    hub = GitHub(options.repository, os.environ.get("GH_TOKEN"))
    pulls = {pull.number: pull for pull in hub.open_pulls() if pull.same_repository}
    git.fetch(pulls)
    main_commit = git.commit(MAIN_REF)
    lines = [HEADER, f"alea {secrets.token_hex(16)}", f"valable {options.start} a {options.end}"]
    lines += [f"gel {start} a {end}" for start, end in options.freeze]
    covered: set[int] = set()
    for number in options.numbers:
        lines += _proposed_lines(number, pulls, git, main_commit, listed=options.numbers, covered=covered)
    text = "\n".join(lines)
    print(text)
    try:
        approval = parse_approval(text)
    except ApprovalError as error:
        print(f"# LISTE INUTILISABLE : {error}")
        return 1
    # Une faute de jour dans un gel se voit mieux en toutes lettres.
    for freeze in approval.freezes:
        minutes = int((freeze.end - freeze.start).total_seconds() // 60)
        print(f"# gel : {DAYS[freeze.start.weekday()]} {freeze.start:%d/%m/%Y à %H:%M} UTC, durée {minutes} minutes")
    print(f"# empreinte de la liste : {approval.digest}")
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="merge_queue", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("pass", help="une passe de la file, réglée par l'environnement")
    proposal = commands.add_parser("propose", help="prépare une liste, en lecture seule")
    proposal.add_argument("numbers", nargs="+", type=int)
    proposal.add_argument("--repository", default="Phataf/ai-trader")
    proposal.add_argument("--start", required=True, help="AAAA-MM-JJTHH:MMZ")
    proposal.add_argument("--end", required=True, help="AAAA-MM-JJTHH:MMZ")
    proposal.add_argument("--freeze", nargs=2, action="append", default=[], metavar=("DEBUT", "FIN"))
    return parser


def main(argv: Sequence[str]) -> int:
    options = _parser().parse_args(argv)
    return run_pass() if options.command == "pass" else propose(options)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
