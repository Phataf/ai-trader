"""Ce que le propriétaire a demandé d'ajouter à la règle des alertes avant son commit (règle v8, 2026-12-25).

- Une réponse du courtier pas enregistrée a sa phrase et sa fin, commande par commande. Elle n'est pas urgente.
- Un ordre inconnu devient urgent dès qu'un arrêt d'urgence « tout fermer » est demandé, avant ou après sa ligne.
- Un défaut de l'arrêt d'urgence qui cesse ne fait jamais dire que ses fermetures sont finies. Un arrêt qui ne ferme
  rien, et une position sans stop, partent seuls et tout de suite.
- Les délais écrits dans la page sont ceux du code.
- Aucune phrase ne promet ce que le code ne fait pas toujours : une fermeture qui part, un stop en place.

Canaux factices, journaux sur le poste. Aucun réseau, aucun coffre, aucune base.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.unit.test_notify_critical_lines import Log, states
from tests.unit.test_notify_durable import REF, SENT, Channel, Post
from tests.unit.test_notify_kill_switch_watch import dog
from traderia.core.contracts.enums import KillSwitchLevel
from traderia.notify.critical_lines import ENDS, KNOWN, STARTED, URGENT, URGENT_UNDER_STOP, CriticalLines
from traderia.notify.exit_alert_reader import SILENT_AFTER_SECONDS, ExitIncident
from traderia.notify.grouping import ALONE
from traderia.notify.incidents import (
    EMAIL_AFTER,
    EMAIL_AFTER_REFUSALS,
    EMAIL_QUICK,
    EMAIL_SPACING,
    EMAIL_SPACING_BUSY,
    RETRY_DELAYS,
    AlertJournal,
    Event,
    Nature,
)
from traderia.notify.mail import REFUSED_PASSWORD_SECONDS

pytestmark = pytest.mark.unit

NOT_WRITTEN, WRITTEN = "outcome_report.not_written", "outcome_report.written_at_last"
UNKNOWN_ORDER, UNREAD_ORDERS = "xm_reading.orders_unknown", "xm_reading.orders_unread"
ORDERS_READ = "xm_reading.orders_read_again"
BOOK = "exit_journal_unreadable"
TOLD = (Nature.EXITS_NOT_DECIDED, Nature.BOOK_UNREAD, Nature.SERVICE_SILENT, Nature.STOPPED_WITH_POSITIONS)
CLOSE_ALL, PAUSE, NONE = KillSwitchLevel.CLOSE_ALL_AND_LOCK, KillSwitchLevel.PAUSE_ENTRIES, KillSwitchLevel.NONE


@pytest.fixture
def log(tmp_path: Path) -> Log:
    return Log(tmp_path)


# --- une réponse du courtier pas enregistrée --------------------------------------------------------------------------


def test_an_answer_not_recorded_is_told_once_and_is_not_urgent(log: Log) -> None:
    for _ in range(3):
        log.write(NOT_WRITTEN, command_id="ordre-1", order_ticket=987654321, status="FILLED")
    (text,) = log.told()
    assert "pas pu être enregistrée" in text and "réessaie" in text and not text.startswith("ALERTE")
    assert "987654321" not in text and "ordre-1" not in text and NOT_WRITTEN not in URGENT | URGENT_UNDER_STOP
    assert "ordre-1" not in log.journal_path.read_text("utf-8")  # « c-1 » se trouvait par hasard dans un uuid


def test_the_answer_of_one_order_recorded_does_not_end_the_other(log: Log) -> None:
    for command in ("c-1", "c-2"):
        log.write(NOT_WRITTEN, command_id=command)
    log.told()
    log.write(WRITTEN, "warning", command_id="c-1")
    assert log.told() == [] and len(log.lines.open()) == 1
    log.write(WRITTEN, "warning", command_id="c-2")
    (text,) = log.told()
    assert "terminé" in text and log.lines.open() == ()


def test_only_that_line_counts_by_command(log: Log) -> None:
    """Ailleurs, une commande de plus n'est pas un cas de plus : l'effet est le même."""
    log.write("missing_numbers.not_found", command_id="c-1")
    assert len(log.told()) == 1
    log.write("missing_numbers.not_found", command_id="c-2")
    assert log.told() == [] and [event for event, known in KNOWN.items() if known.by_command] == [NOT_WRITTEN]


# --- un ordre inconnu, avec ou sans arrêt d'urgence -------------------------------------------------------------------


def test_an_unknown_order_is_urgent_only_under_an_emergency_stop(log: Log) -> None:
    log.write(UNKNOWN_ORDER, order_tickets=[987654321])
    (notice,) = log.lines.read()
    assert not notice.urgent and not notice.text.startswith("ALERTE") and "987654321" not in notice.text


def test_an_unknown_order_seen_under_the_stop_is_urgent_at_once(log: Log) -> None:
    log.stop = True
    log.write(UNKNOWN_ORDER)
    (notice,) = log.lines.read()
    assert notice.urgent and notice.text.startswith("ALERTE") and "Retirez cet ordre" in notice.text


def test_a_stop_asked_after_the_line_makes_it_urgent_without_another_line(log: Log) -> None:
    log.write(UNKNOWN_ORDER)
    log.told()
    log.stop = True
    (notice,) = log.lines.read()
    assert notice.urgent and notice.text.startswith("ALERTE") and "arrêt d'urgence est demandé" in notice.text
    log.write(UNKNOWN_ORDER)
    assert log.lines.read() == [] and states(log) == [Event.OPENED]  # dit une fois, et c'est le même incident


def test_a_stop_asked_while_the_watchdog_was_down_is_told_at_its_start_and_never_twice(log: Log) -> None:
    log.write(UNKNOWN_ORDER)
    log.told()
    log.stop = True
    log.start()
    (notice,) = log.lines.read()
    assert notice.urgent
    log.start()
    assert log.lines.read() == []


def test_a_stop_changes_no_other_line(log: Log) -> None:
    for event in (UNREAD_ORDERS, NOT_WRITTEN, "xm_prices.lasting"):
        log.write(event)
    log.told()
    log.stop = True
    assert log.lines.read() == [] and frozenset({UNKNOWN_ORDER}) == URGENT_UNDER_STOP


def test_an_unknown_order_over_is_not_made_urgent(log: Log) -> None:
    log.write(UNKNOWN_ORDER)
    log.told()
    log.write(ORDERS_READ, "info")
    log.stop = True
    (text,) = log.told()
    assert "terminé" in text and log.lines.open() == ()


def test_the_message_still_waiting_for_a_summary_leaves_alone_at_once(tmp_path: Path) -> None:
    """Par la voie entière : le journal du service, l'incident, puis l'envoi."""
    post, log, asked = Post(tmp_path, Channel(SENT)), Log(tmp_path), [False]
    lines = CriticalLines(
        log.path, account_ref=REF, monotonic=post.ticks, journal=post.journal, stop_asked=lambda: asked[0]
    )
    earlier = ("runtime.integrity_broken", "exit_duty_not_written", "xm_mandate.unread")
    assert len(earlier) == ALONE
    for event in (*earlier, UNKNOWN_ORDER):
        log.write(event)
    lines.read()
    post.wait(1)
    assert len(post.telegram.texts) == ALONE  # l'ordre inconnu attend le résumé
    asked[0] = True
    lines.read()
    assert [one.urgent for one in AlertJournal(tmp_path / "alertes.jsonl").waiting()] == [True]  # gardé sur le poste
    post.wait(1)
    assert len(post.telegram.texts) == ALONE + 1
    assert "ALERTE" in post.telegram.texts[-1] and "Retirez cet ordre" in post.telegram.texts[-1]


@pytest.mark.parametrize(
    ("levels", "asked"),
    [
        ([None], True),  # jamais lu : dans ce doute, l'alerte part plus vite
        ([NONE], False),
        ([PAUSE], False),  # une pause n'est pas un arrêt d'urgence
        ([CLOSE_ALL], True),
        ([CLOSE_ALL, None], True),  # une lecture manquée garde le dernier niveau
        ([NONE, None], False),
        ([CLOSE_ALL, NONE], False),
    ],
)
def test_the_watchdog_knows_whether_the_stop_is_asked(levels: list[KillSwitchLevel | None], asked: bool) -> None:
    watchdog, _ = dog(levels)
    assert watchdog.stop_asked  # avant toute lecture
    for _ in levels:
        watchdog.tick()
    assert watchdog.stop_asked is asked


# --- l'arrêt d'urgence et les positions sans stop ---------------------------------------------------------------------

DEFECTS = ("stop_unread", "stop_not_copied", "not_hedging", "close_by_ticket_unproven")
NOT_CLOSED_BY_US = ("unexplained", "foreign_missing", "unjudged")


@pytest.mark.parametrize("defect", DEFECTS)
def test_the_end_of_a_defect_of_the_stop_never_says_the_closing_is_over(log: Log, defect: str) -> None:
    """La même ligne finit quatre défauts et nomme ceux qui ont cessé. « Ferme des positions » n'a pas de fin."""
    log.write("emergency_exits.closing", position_tickets=[7])
    log.write(f"emergency_exits.{defect}")
    log.told()
    log.write("emergency_exits.cleared", "warning", ended=[f"emergency_exits.{defect}"])
    (text,) = log.told()
    assert "terminé" in text and KNOWN["emergency_exits.closing"].text not in text
    assert [one.line for one in log.lines.open()] == ["emergency_exits.closing"]


@pytest.mark.parametrize("ended", [[], ["emergency_exits.not_hedging"], None, "emergency_exits.stop_unread"])
def test_a_defect_the_end_does_not_name_stays_open(log: Log, ended: object) -> None:
    log.write("emergency_exits.stop_unread")
    log.told()
    log.write("emergency_exits.cleared", "warning", ended=ended)
    assert log.told() == [] and len(log.lines.open()) == 1


@pytest.mark.parametrize("line", [f"emergency_exits.{one}" for one in DEFECTS])
def test_an_emergency_stop_that_closes_nothing_is_urgent(log: Log, line: str) -> None:
    log.write(line)
    (notice,) = log.lines.read()
    assert notice.urgent


@pytest.mark.parametrize("fault", ["missing", *NOT_CLOSED_BY_US])
def test_a_position_without_a_stop_is_urgent_and_ends_position_by_position(log: Log, fault: str) -> None:
    log.write(f"stop_exits.{fault}", position_tickets=[7, 8])
    (notice,) = log.lines.read()
    assert notice.urgent and ("ne la ferme pas" in notice.text) is (fault in {"unexplained", "foreign_missing"})
    log.write("stop_exits.cleared", "warning", position_tickets=[7])
    assert log.told() == [] and len(log.lines.open()) == 1
    log.write("stop_exits.cleared", "warning", position_tickets=[8])
    (text,) = log.told()
    assert "terminé" in text and log.lines.open() == ()


def test_a_position_without_a_stop_then_closed_is_one_fact(log: Log) -> None:
    log.write("stop_exits.missing", position_tickets=[7])
    log.write("stop_exits.closing", position_tickets=[7])
    assert len(log.told()) == 1


def test_a_wider_stop_is_told_and_is_not_urgent(log: Log) -> None:
    log.write("stop_exits.wider", position_tickets=[7])
    (notice,) = log.lines.read()
    assert not notice.urgent


# --- les délais de la page --------------------------------------------------------------------------------------------


def test_the_delays_written_in_the_page_are_those_of_the_code() -> None:
    assert RETRY_DELAYS == (30, 60, 120, 300, 600)
    assert (EMAIL_AFTER_REFUSALS, EMAIL_QUICK) == (3, 10)
    assert [one.total_seconds() for one in (EMAIL_AFTER, EMAIL_SPACING, EMAIL_SPACING_BUSY)] == [120, 120, 300]
    assert (REFUSED_PASSWORD_SECONDS, SILENT_AFTER_SECONDS) == (3600, 180)


# --- ce que les phrases ne promettent pas -----------------------------------------------------------------------------


def test_no_sentence_says_that_positions_are_closed_when_they_are_only_asked_to_be(log: Log) -> None:
    log.write("emergency_exits.closing")
    (text,) = log.told()
    assert "demande la fermeture" in text and "Vérifiez" in text and "ferme des positions" not in text


SENTENCES = [*(known.text for known in KNOWN.values()), *(ExitIncident(one).text() for one in Nature if one in TOLD)]
PROMISES = ("partent toujours", "fermetures partent", "garde le dernier", "reste en place", "ferme des", "la ferme.")


@pytest.mark.parametrize("promise", PROMISES)
def test_no_sentence_promises_what_the_program_does_not_always_do(promise: str) -> None:
    """« Ne la ferme pas. » est un aveu, pas une promesse : la forme affirmative seule est refusée."""
    assert [text for text in SENTENCES if promise in text] == []


@pytest.mark.parametrize("line", ["base_outage.lasting", "xm_connection.unproven"])
def test_where_a_stop_is_named_as_protection_nothing_else_is_said_to_protect(line: str) -> None:
    text = KNOWN[line].text
    assert "Seul le stop du courtier protège" in text
    assert "aucune fermeture ne part" in text or "Aucun ordre ne part, même une fermeture" in text


def test_the_stop_that_could_not_be_put_is_the_emergency_stop() -> None:
    text = KNOWN["base_outage.stop_not_in_place"].text
    assert "l'arrêt d'urgence n'a pas pu se poser" in text and "son stop" not in text


def test_an_unread_mandate_is_said_to_decide_nothing_any_more(log: Log) -> None:
    """Le code oublie le mandat qui ne se relit pas : il ne garde jamais le précédent."""
    log.write("xm_mandate.unread")
    (text,) = log.told()
    assert "ne se décident plus" in text and "dernier mandat" not in text


@pytest.mark.parametrize("line", ["runtime.exit_command_unread", "management_command_previous_unreadable"])
def test_a_close_perhaps_already_gone_is_never_said_not_gone(line: str) -> None:
    text = KNOWN[line].text
    assert "ne sait pas si une fermeture est déjà partie" in text and "ne part pas" not in text


def test_a_close_waits_for_a_price_in_the_simulation_and_never_on_xm() -> None:
    """Sur XM, sans prix du symbole, une fermeture part au dernier prix de la position (ADR 0058, § 8)."""
    assert "Une fermeture attend" in KNOWN["undated_price.still"].text
    assert "fermeture" not in KNOWN["xm_prices.lasting"].text


# --- le carnet des fermetures illisible -------------------------------------------------------------------------------


def test_an_unreadable_book_is_urgent_and_says_that_nothing_leaves(log: Log) -> None:
    log.write(BOOK, account_ref=None)  # le code ne nomme pas le compte sur cette ligne
    (notice,) = log.lines.read()
    assert notice.urgent and notice.text.startswith("ALERTE") and "aucune fermeture ni aucune annulation" in notice.text


def test_the_book_read_at_last_ends_the_incident(log: Log) -> None:
    log.write(BOOK, account_ref=None)
    log.told()
    log.write("exit_journal_rebuilt", "info", account_ref=None, open_exits=0)
    (text,) = log.told()
    assert "terminé" in text and log.lines.open() == ()


def test_a_book_read_at_the_first_try_says_nothing(log: Log) -> None:
    log.write("exit_journal_rebuilt", "info", account_ref=None, open_exits=0)
    assert log.told() == []


# --- un message de fin ne demande rien --------------------------------------------------------------------------------

GESTURE = re.compile(r"\b[A-ZÉ]?[a-zé]+ez\b")  # tout verbe à l'impératif : Fermez, Regardez, Posez, comptez


@pytest.mark.parametrize("end", sorted(set(ENDS) - {STARTED}))
def test_an_end_never_asks_for_a_gesture(log: Log, end: str) -> None:
    for line in ENDS[end]:
        log.write(line)
        log.told()
        log.write(end, "warning", ended=[line])
        (text,) = log.told()
        assert "terminé :" in text
        assert GESTURE.findall(text) == [] and len(text.split("terminé :")[1].strip()) > 20


def test_the_gesture_is_asked_when_the_line_comes(log: Log) -> None:
    log.write("base_outage.limit_reached")
    (text,) = log.told()
    assert "Fermez vous-même vos positions." in text


# --- le problème nommé sous l'arrêt -----------------------------------------------------------------------------------


def test_a_problem_named_under_the_stop_is_said_unfinished_not_seen_again(log: Log) -> None:
    """Aucune ligne neuve ne l'a montré : seul l'arrêt est nouveau."""
    log.write(UNKNOWN_ORDER)
    log.told()
    log.stop = True
    (text,) = log.told()
    assert "n'est pas terminé" in text and "dure" not in text


def test_a_restart_recalls_the_facts_and_only_asks_to_look(log: Log) -> None:
    """Après un redémarrage, rien ne dit que le problème dure : le message ne fait fermer aucune position."""
    log.write("base_outage.limit_reached")
    log.write("emergency_exits.close_by_ticket_unproven")
    log.told()
    log.write("xm_service.started", "info")
    (text,) = log.told()
    assert "La base ne permet plus de fermer" in text and "ne ferme aucune position" in text
    assert "Fermez" not in text and text.endswith("Regardez le terminal.")
