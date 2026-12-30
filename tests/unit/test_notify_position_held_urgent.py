"""Une position que le programme ne peut plus fermer : l'alerte part seule et tout de suite, même après d'autres.

Vrais : ce qui écrit la ligne, le lecteur du journal, l'incident, le regroupement et l'envoi. Faux : le canal, qui garde
les messages. Aucun réseau, aucun coffre, aucune base. Urgente ne veut pas dire répétée : le rappel est une autre pièce.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final
from uuid import UUID

import pytest
from structlog.testing import capture_logs

from tests.unit.test_notify_critical_lines import Log
from tests.unit.test_notify_durable import REF, SENT, Channel, Post
from traderia.control_service.damaged_closes import HELD, DamagedCloses
from traderia.notify.critical_lines import KNOWN, URGENT, CriticalLines
from traderia.notify.grouping import ALONE

pytestmark = pytest.mark.unit

FIRST, SECOND = 9_000_501, 9_000_502
OTHERS: Final = (
    "management_command_book_failed",
    "xm_sending.interrupted",
    "xm_exits.end_not_written",
    "exit_positions_account_mismatch",
)
"""Critiques sans être urgentes. La dernière attend déjà un résumé quand la position est dite."""


class Desk:
    """Le service écrit son journal ; un autre programme le lit, puis envoie."""

    def __init__(self, folder: Path) -> None:
        self.log, self.post = Log(folder), Post(folder, Channel(SENT))
        self.closes = DamagedCloses(REF, damaged=frozenset[UUID], monotonic=self.post.ticks)
        self.lines = CriticalLines(
            self.log.path,
            account_ref=REF,
            monotonic=self.post.ticks,
            journal=self.post.journal,
            stop_asked=lambda: False,
        )

    def others(self) -> None:
        for line in OTHERS:
            self.log.write(line)
        self.sends(1)

    def holds(self, *tickets: int) -> None:
        with capture_logs() as written:
            self.closes.positions_held(frozenset(tickets))
        for line in written:
            fields = {key: value for key, value in line.items() if key not in {"event", "log_level", "account_ref"}}
            self.log.write(line["event"], line["log_level"], **fields)

    def sends(self, seconds: float) -> None:
        self.lines.read()
        self.post.wait(seconds)

    @property
    def texts(self) -> list[str]:
        return self.post.telegram.texts

    def about(self) -> list[str]:
        fact = KNOWN[HELD].text.partition(" : ")[0]
        return [text for text in self.texts if fact in text]


@pytest.fixture
def desk(tmp_path: Path) -> Desk:
    return Desk(tmp_path)


def test_it_leaves_alone_and_at_once_even_after_three_other_messages(desk: Desk) -> None:
    assert not URGENT & set(OTHERS)
    desk.others()
    assert len(desk.texts) == ALONE  # la quatrième attend le résumé
    desk.holds(FIRST)
    desk.sends(1)
    assert len(desk.texts) == ALONE + 1
    assert desk.texts[-1] == f"ALERTE – Trader IA – {KNOWN[HELD].text}" and str(FIRST) not in desk.texts[-1]


def test_a_second_position_is_told_at_once_too(desk: Desk) -> None:
    desk.others()
    desk.holds(FIRST)
    desk.sends(1)
    desk.holds(FIRST, SECOND)
    desk.sends(1)
    assert len(desk.about()) == 2 and desk.texts[-1] == desk.about()[-1]
    assert desk.texts[-1].startswith("ALERTE – Trader IA – Cela s'étend : ") and desk.texts[-1].endswith("(2 cas)")


def test_urgent_does_not_mean_repeated(desk: Desk) -> None:
    """La ligne se redit au journal toutes les cinq minutes ; le téléphone, lui, n'en reçoit qu'un message."""
    for _ in range(5):
        desk.holds(FIRST)
        desk.sends(300)
    assert desk.log.path.read_text(encoding="utf-8").count(HELD) == 5
    assert len(desk.about()) == 1
