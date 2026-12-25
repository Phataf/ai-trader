"""La file de fusion n'agit que sur ce que le propriétaire a approuvé, et s'arrête au moindre doute."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from scripts.merge_queue.github_api import GitHubError

from tests.merge_queue_support import NOW, RULES, Bench

pytestmark = pytest.mark.unit


@pytest.fixture
def bench(tmp_path: Path) -> Bench:
    return Bench(tmp_path)


def move_main(bench: Bench, files: dict[str, str | None]) -> None:
    bench.hub.set_main(bench.git.commit(files, bench.hub.main))
    bench.hub.report(bench.hub.main)


# Enchaînement --------------------------------------------------------------------------------------------------------


def test_merges_in_order_and_updates_the_next_branch_at_once(bench: Bench) -> None:
    first = bench.hub.open(1, {"docs/a.md": "a\n"})
    second = bench.hub.open(2, {"docs/b.md": "b\n"})
    entries = (f"1 tete={first}", f"2 tete={second}")
    assert bench.run(*entries) == ["merge 1", "update 2"]
    assert bench.run(*entries) == []  # contrôles pas encore rendus
    bench.finish_checks(2)
    assert bench.run(*entries) == ["merge 2"]
    assert "PR 1 fusionnée" in bench.journal and "PR 2 fusionnée" in bench.journal
    assert bench.journal.count("toutes les PR de la liste sont fusionnées") == 1
    assert bench.run(*entries) == []
    assert bench.journal.count("toutes les PR de la liste sont fusionnées") == 1


def test_a_pull_request_out_of_the_list_is_never_touched(bench: Bench) -> None:
    head = bench.hub.open(1, {"docs/a.md": "a\n"})
    bench.hub.open(2, {"docs/b.md": "b\n"})
    bench.run(f"1 tete={head}")
    assert not bench.hub.pulls[2].merged and bench.hub.actions == ["merge 1"]


def test_a_blocked_pull_request_stops_its_dependents_only(bench: Bench) -> None:
    first = bench.hub.open(1, {"docs/a.md": "a\n"}, draft=True)
    second = bench.hub.open(2, {"docs/b.md": "b\n"})
    third = bench.hub.open(3, {"docs/c.md": "c\n"})
    actions = bench.run(f"1 tete={first}", f"2 tete={second} apres=1", f"3 tete={third}")
    assert actions == ["merge 3"]
    assert "PR 2 : attend une autre PR (PR 1)" in bench.said


# Ce que le propriétaire a approuvé -----------------------------------------------------------------------------------


def test_an_update_from_main_keeps_the_approval(bench: Bench) -> None:
    head = bench.hub.open(1, {"docs/a.md": "a\n"})
    move_main(bench, {"docs/z.md": "z\n"})
    assert bench.run(f"1 tete={head}") == ["update 1"]
    bench.finish_checks(1)
    assert bench.run(f"1 tete={head}") == ["merge 1"]


def test_a_new_commit_after_the_approval_blocks(bench: Bench) -> None:
    head = bench.hub.open(1, {"docs/a.md": "a\n"})
    pushed = bench.git.commit({"docs/a.md": "autre\n"}, head)
    bench.hub.push(1, pushed)
    bench.hub.report(pushed)
    assert bench.run(f"1 tete={head}") == []
    assert "@proprietaire" in bench.journal and "modifiée depuis votre approbation" in bench.journal


def test_a_line_slipped_into_an_update_from_main_blocks(bench: Bench) -> None:
    head = bench.hub.open(1, {"docs/a.md": "a\n"})
    move_main(bench, {"docs/z.md": "z\n"})
    honest = bench.git.merge(head, bench.hub.main)
    altered = bench.git.commit({"docs/a.md": "glissée\n"}, honest)
    forged = bench.git.commit_tree(bench.git.run("rev-parse", f"{altered}^{{tree}}"), head, bench.hub.main)
    bench.hub.push(1, forged)
    bench.hub.report(forged)
    assert bench.run(f"1 tete={head}") == []
    assert "modifiée depuis votre approbation" in bench.journal


def test_merging_another_branch_after_the_approval_blocks(bench: Bench) -> None:
    head = bench.hub.open(1, {"docs/a.md": "a\n"})
    other = bench.git.commit({"docs/b.md": "b\n"}, bench.hub.main)
    bench.hub.push(1, bench.git.merge(head, other))
    bench.finish_checks(1)
    assert bench.run(f"1 tete={head}") == []


def test_a_rewritten_branch_blocks(bench: Bench) -> None:
    head = bench.hub.open(1, {"docs/a.md": "a\n"})
    bench.hub.push(1, bench.git.commit({"docs/a.md": "réécrite\n"}, bench.hub.main))
    bench.finish_checks(1)
    assert bench.run(f"1 tete={head}") == []


@pytest.mark.parametrize(
    ("state", "reason"),
    [
        ({"draft": True}, "brouillon"),
        ({"base": "autre"}, "ne vise pas main"),
        ({"is_open": False}, "fermée sans fusion"),
    ],
)
def test_a_pull_request_that_is_not_ready_blocks(bench: Bench, state: dict[str, Any], reason: str) -> None:
    head = bench.hub.open(1, {"docs/a.md": "a\n"}, **state)
    assert bench.run(f"1 tete={head}") == []
    assert reason in bench.journal


def test_a_pull_request_from_a_fork_is_not_merged(bench: Bench) -> None:
    head = bench.hub.open(1, {"docs/a.md": "a\n"}, same_repository=False)
    assert bench.run(f"1 tete={head}") == []


def test_a_conflict_is_reported_and_never_resolved(bench: Bench) -> None:
    head = bench.hub.open(1, {"README.md": "a\nbranche\nc\n"})
    move_main(bench, {"README.md": "a\nmain\nc\n"})
    assert bench.run(f"1 tete={head}") == []
    assert "conflit avec main" in bench.journal and bench.hub.pulls[1].head == head


# PR contenue dans une autre ------------------------------------------------------------------------------------------


def test_a_contained_pull_request_must_be_declared(bench: Bench) -> None:
    inner = bench.hub.open(1, {"docs/a.md": "a\n"})
    outer = bench.hub.open(2, {"docs/b.md": "b\n"}, parent=inner)
    assert bench.run(f"2 tete={outer}") == []
    assert "contient la PR 1, non déclarée" in bench.journal
    assert bench.run(f"2 tete={outer} inclut=1") == ["merge 2"]
    assert bench.hub.pulls[1].merged


def test_a_contained_draft_blocks(bench: Bench) -> None:
    inner = bench.hub.open(1, {"docs/a.md": "a\n"}, draft=True)
    outer = bench.hub.open(2, {"docs/b.md": "b\n"}, parent=inner)
    assert bench.run(f"2 tete={outer} inclut=1") == []


def _built_on_an_old_version(bench: Bench) -> tuple[str, str]:
    """PR 2 bâtie sur la PR 1, qui a reçu un commit depuis."""
    old = bench.hub.open(1, {"docs/a.md": "a\n"}, draft=True)
    outer = bench.hub.open(2, {"docs/b.md": "b\n"}, parent=old)
    current = bench.git.commit({"docs/c.md": "c\n"}, old)
    bench.hub.push(1, current)
    bench.finish_checks(1)
    return current, outer


@pytest.mark.parametrize("declared", ["", " inclut=1"])
def test_an_old_version_of_another_pull_request_blocks(bench: Bench, declared: str) -> None:
    _, outer = _built_on_an_old_version(bench)
    assert bench.run(f"2 tete={outer}{declared}") == []
    assert "partage des commits avec la PR 1, sans contenir sa version actuelle" in bench.journal


def test_a_shared_commit_enters_with_the_pull_request_listed_first(bench: Bench) -> None:
    current, outer = _built_on_an_old_version(bench)
    bench.hub.pulls[1] = replace(bench.hub.pulls[1], draft=False)
    assert bench.run(f"1 tete={current}") == []  # rien ne dit laquelle des deux a apporté le commit commun
    assert bench.run(f"1 tete={current}", f"2 tete={outer} apres=1") == ["merge 1", "update 2"]


def test_a_contained_pull_request_put_back_to_draft_before_the_merge_blocks(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    inner = bench.hub.open(1, {"docs/a.md": "a\n"})
    outer = bench.hub.open(2, {"docs/b.md": "b\n"}, parent=inner)
    judged = bench.hub.check_runs

    def draft_meanwhile(commit: str) -> object:
        bench.hub.pulls[1] = replace(bench.hub.pulls[1], draft=True)
        return judged(commit)

    monkeypatch.setattr(bench.hub, "check_runs", draft_meanwhile)
    assert bench.run(f"2 tete={outer} inclut=1") == []


def test_a_declared_pull_request_that_is_absent_blocks(bench: Bench) -> None:
    bench.hub.open(1, {"docs/a.md": "a\n"})
    head = bench.hub.open(2, {"docs/b.md": "b\n"})
    assert bench.run(f"2 tete={head} inclut=1") == []
    assert "ne contient pas la PR 1" in bench.journal


def test_a_pull_request_waits_for_a_contained_one_listed_before(bench: Bench) -> None:
    inner = bench.hub.open(1, {"docs/a.md": "a\n"})
    outer = bench.hub.open(2, {"docs/b.md": "b\n"}, parent=inner)
    entries = (f"1 tete={inner}", f"2 tete={outer}")
    assert bench.run(*entries) == ["merge 1", "update 2"]
    assert "bloquée" not in bench.journal


def test_a_pull_request_waits_for_all_those_listed_before_that_it_contains(bench: Bench) -> None:
    first = bench.hub.open(1, {"docs/a.md": "a\n"})
    second = bench.hub.open(2, {"docs/b.md": "b\n"}, parent=first)
    third = bench.hub.open(3, {"docs/c.md": "c\n"}, parent=second)
    assert bench.run(f"2 tete={second} inclut=1", f"3 tete={third}") == ["merge 2", "update 3"]
    assert "bloquée" not in bench.journal


# Changements sensibles -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("files", "label"),
    [
        ({"src/traderia/control/risk.py": "1\n"}, "control"),
        ({"src/traderia/mt5/session.py": "1\n"}, "mt5"),
        ({"src/traderia/core/signing.py": "1\n"}, "core"),
        ({"nouveau/x.py": "1\n"}, "nouveau"),
        ({"tests/test_x.py": "2\n"}, "essais"),
        ({"tests/test_x.py": None}, "essais"),
    ],
)
def test_a_sensitive_change_must_be_named(bench: Bench, files: dict[str, str | None], label: str) -> None:
    head = bench.hub.open(1, files)
    assert bench.run(f"1 tete={head}") == []
    assert f"touche {label}, à nommer dans la liste" in bench.journal
    assert bench.run(f"1 tete={head} sensible={label}") == ["merge 1"]


@pytest.mark.parametrize(
    "path", ["docs/adr/0061.md", "schemas/A.schema.json", ".github/workflows/ci.yml", "pytest.ini"]
)
def test_an_adr_a_contract_or_a_workflow_is_left_to_the_owner(bench: Bench, path: str) -> None:
    reserved = bench.hub.open(1, {path: "texte\n"})
    ordinary = bench.hub.open(2, {"docs/b.md": "b\n"})
    entries = (f"1 tete={reserved}", f"2 tete={ordinary}")
    assert bench.run(*entries) == ["merge 2", "update 1"]
    bench.finish_checks(1)
    assert bench.run(*entries) == [] and bench.run(*entries) == []
    assert bench.journal.count("fusion par le propriétaire") == 1
    assert not bench.hub.pulls[1].merged


# Contrôles et protections --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "skipped", "neutral", "timed_out"])
def test_only_success_counts(bench: Bench, conclusion: str) -> None:
    head = bench.hub.open(1, {"docs/a.md": "a\n"})
    bench.finish_checks(1, integration_pg=conclusion)
    assert bench.run(f"1 tete={head}") == []
    assert "contrôle rouge : integration-pg" in bench.journal


def test_a_check_published_by_another_application_does_not_count(bench: Bench) -> None:
    head = bench.hub.open(1, {"docs/a.md": "a\n"})
    bench.hub.runs[head] = tuple(replace(run, app_id=1) for run in bench.hub.runs[head])
    assert bench.run(f"1 tete={head}") == []


def test_checks_that_never_start_are_reported_after_an_hour(bench: Bench) -> None:
    head = bench.hub.open(1, {"docs/a.md": "a\n"})
    del bench.hub.runs[head]
    assert bench.run(f"1 tete={head}") == [] and "jamais lancé" not in bench.journal
    bench.now = NOW + timedelta(minutes=61)
    assert bench.run(f"1 tete={head}") == [] and "contrôle jamais lancé" in bench.journal


def test_a_red_main_stops_everything(bench: Bench) -> None:
    head = bench.hub.open(1, {"docs/a.md": "a\n"})
    bench.hub.report(bench.hub.main, ui="failure")
    assert bench.run(f"1 tete={head}") == []
    assert "main est rouge" in bench.journal


def test_a_main_still_running_refers_to_the_previous_result(bench: Bench) -> None:
    bench.hub.report(bench.hub.main, ui="failure")
    bench.hub.set_main(bench.git.commit({"docs/z.md": "z\n"}, bench.hub.main))
    head = bench.hub.open(1, {"docs/a.md": "a\n"})
    assert bench.run(f"1 tete={head}") == []
    bench.hub.report(bench.hub.main)
    assert bench.run(f"1 tete={head}") == ["merge 1"]


def test_a_main_without_any_result_stops_everything(bench: Bench) -> None:
    head = bench.hub.open(1, {"docs/a.md": "a\n"})
    del bench.hub.runs[bench.hub.main]
    assert bench.run(f"1 tete={head}") == []
    assert "aucun résultat complet" in bench.journal


def test_a_main_whose_checks_never_start_stops_everything(bench: Bench) -> None:
    move_main(bench, {"docs/z.md": "z\n"})
    del bench.hub.runs[bench.hub.main]
    head = bench.hub.open(1, {"docs/a.md": "a\n"})
    bench.now = NOW + timedelta(minutes=61)
    assert bench.run(f"1 tete={head}") == []
    assert "contrôles jamais lancés sur main" in bench.journal


@pytest.mark.parametrize("missing", ["pull_request", "required_status_checks", "non_fast_forward", "deletion"])
def test_a_weakened_protection_stops_everything(bench: Bench, missing: str) -> None:
    head = bench.hub.open(1, {"docs/a.md": "a\n"})
    bench.hub.rules = [rule for rule in RULES if rule["type"] != missing]
    assert bench.run(f"1 tete={head}") == []
    assert "protections de main affaiblies" in bench.journal


# Gels, lecture seule et refus de GitHub ------------------------------------------------------------------------------


def test_read_only_writes_nothing_and_says_what_it_would_do(bench: Bench) -> None:
    head = bench.hub.open(1, {"docs/a.md": "a\n"})
    assert bench.run(f"1 tete={head}", execute=False) == []
    assert bench.hub.comments == []
    assert "Rien n'est fait : la prochaine action serait la PR 1, prête à fusionner." in bench.said


def test_a_freeze_window_stops_every_write(bench: Bench) -> None:
    head = bench.hub.open(1, {"docs/a.md": "a\n"})
    assert bench.run(f"1 tete={head}", freeze="gel 2026-12-25T11:30Z a 2026-12-25T13:00Z") == []
    assert bench.hub.comments == []


def test_a_freeze_that_starts_during_the_pass_stops_the_next_action(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = bench.hub.open(1, {"docs/a.md": "a\n"})
    second = bench.hub.open(2, {"docs/b.md": "b\n"})
    merge = bench.hub.merge

    def merge_then_freeze(number: int, expected_head: str) -> bool:
        done = merge(number, expected_head)
        bench.now = NOW + timedelta(minutes=30)
        return done

    monkeypatch.setattr(bench.hub, "merge", merge_then_freeze)
    freeze = "gel 2026-12-25T12:30Z a 2026-12-25T13:00Z"
    assert bench.run(f"1 tete={first}", f"2 tete={second}", freeze=freeze) == ["merge 1"]


@pytest.mark.parametrize(("start", "actions"), [("12:05", []), ("12:06", ["merge 1"])])
def test_the_queue_closes_five_minutes_before_a_freeze(bench: Bench, start: str, actions: list[str]) -> None:
    head = bench.hub.open(1, {"docs/a.md": "a\n"})
    freeze = f"gel 2026-12-25T{start}Z a 2026-12-25T13:00Z"
    assert bench.run(f"1 tete={head}", freeze=freeze) == actions


def test_the_time_is_read_again_after_the_last_answer_of_github(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    head = bench.hub.open(1, {"docs/a.md": "a\n"})
    read = bench.hub.pull

    def slow_read(number: int) -> object:
        bench.now = NOW + timedelta(minutes=30)
        return read(number)

    monkeypatch.setattr(bench.hub, "pull", slow_read)
    assert bench.run(f"1 tete={head}", freeze="gel 2026-12-25T12:30Z a 2026-12-25T13:00Z") == []


def test_a_merge_missing_from_the_journal_is_written_by_a_later_pass(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = bench.hub.open(1, {"docs/a.md": "a\n"})
    second = bench.hub.open(2, {"docs/b.md": "b\n"})
    entries = (f"1 tete={first}", f"2 tete={second}")
    with monkeypatch.context() as patch:
        merge = bench.hub.merge

        def merge_then_fail(number: int, expected_head: str) -> bool:
            patch.setattr(bench.hub, "write_journal", lambda _text: pytest.fail("journal injoignable"))
            return merge(number, expected_head)

        patch.setattr(bench.hub, "merge", merge_then_fail)
        with pytest.raises(pytest.fail.Exception):
            bench.run(*entries)
    assert bench.hub.pulls[1].merged and "PR 1 fusionnée" not in bench.journal
    bench.run(*entries)
    bench.run(*entries)
    assert bench.journal.count("PR 1 fusionnée") == 1


def test_a_merge_whose_answer_is_lost_is_neither_repeated_nor_forgotten(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = bench.hub.open(1, {"docs/a.md": "a\n"})
    second = bench.hub.open(2, {"docs/b.md": "b\n"})
    entries = (f"1 tete={first}", f"2 tete={second}")
    with monkeypatch.context() as patch:
        merge = bench.hub.merge

        def merge_without_answer(number: int, expected_head: str) -> bool:
            merge(number, expected_head)
            raise GitHubError("délai dépassé")

        patch.setattr(bench.hub, "merge", merge_without_answer)
        with pytest.raises(GitHubError):
            bench.run(*entries)
    assert bench.run(*entries) == ["update 2"]
    assert bench.hub.actions == ["merge 1", "update 2"] and bench.journal.count("PR 1 fusionnée") == 1


def test_an_unreadable_journal_stops_the_queue_before_any_action(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    head = bench.hub.open(1, {"docs/a.md": "a\n"})
    bench.run(f"1 tete={head}", execute=False)

    def unreadable() -> tuple[str, ...]:
        raise GitHubError("journal injoignable")

    monkeypatch.setattr(bench.hub, "journal", unreadable)
    with pytest.raises(GitHubError):
        bench.run(f"1 tete={head}")
    assert bench.hub.actions == []


def test_a_main_that_moves_before_the_merge_leads_to_a_new_judgement(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    head = bench.hub.open(1, {"docs/a.md": "a\n"})
    merge = bench.hub.merge

    def main_moves_first(number: int, expected_head: str) -> bool:
        monkeypatch.setattr(bench.hub, "merge", merge)
        move_main(bench, {"docs/z.md": "z\n"})
        return merge(number, expected_head)

    monkeypatch.setattr(bench.hub, "merge", main_moves_first)
    assert bench.run(f"1 tete={head}") == [] and "refuse" not in bench.journal
    assert bench.run(f"1 tete={head}") == ["update 1"]


def test_a_passing_refusal_is_tried_again(bench: Bench) -> None:
    head = bench.hub.open(1, {"docs/a.md": "a\n"})
    bench.hub.refuse = {1}
    assert bench.run(f"1 tete={head}") == []
    bench.hub.refuse = set()
    assert bench.run(f"1 tete={head}") == ["merge 1"]


def test_a_lasting_refusal_is_not_retried_and_the_next_one_goes(bench: Bench) -> None:
    first = bench.hub.open(1, {"docs/a.md": "a\n"})
    second = bench.hub.open(2, {"docs/b.md": "b\n"})
    bench.hub.refuse = {1}
    entries = (f"1 tete={first}", f"2 tete={second}")
    assert bench.run(*entries) == []
    assert bench.run(*entries) == ["merge 2"]
    bench.hub.refuse = set()
    assert bench.run(*entries) == []
    assert bench.journal.count("GitHub refuse la fusion deux fois") == 1


def test_a_branch_that_moves_before_the_merge_is_judged_again(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    head = bench.hub.open(1, {"docs/a.md": "a\n"})
    judged = bench.hub.check_runs

    def push_meanwhile(commit: str) -> object:
        runs = judged(commit)
        if commit == head and bench.hub.pulls[1].head == head:
            bench.hub.push(1, bench.git.commit({"docs/a.md": "autre\n"}, head))
        return runs

    monkeypatch.setattr(bench.hub, "check_runs", push_meanwhile)
    assert bench.run(f"1 tete={head}") == []
    assert not bench.hub.pulls[1].merged


def test_a_pull_request_put_back_to_draft_before_the_merge_is_left_alone(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    head = bench.hub.open(1, {"docs/a.md": "a\n"})
    judged = bench.hub.check_runs

    def draft_meanwhile(commit: str) -> object:
        bench.hub.pulls[1] = replace(bench.hub.pulls[1], draft=True)
        return judged(commit)

    monkeypatch.setattr(bench.hub, "check_runs", draft_meanwhile)
    assert bench.run(f"1 tete={head}") == []


def test_the_same_fact_is_written_once_and_again_for_a_new_list(bench: Bench) -> None:
    head = bench.hub.open(1, {"docs/a.md": "a\n"}, draft=True)
    bench.run(f"1 tete={head}")
    bench.run(f"1 tete={head}")
    assert bench.journal.count("PR 1 : bloquée (brouillon)") == 1
    bench.run(f"1 tete={head} sensible=mt5")
    assert bench.journal.count("PR 1 : bloquée (brouillon)") == 2
