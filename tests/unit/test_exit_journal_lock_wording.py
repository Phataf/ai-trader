"""SQL timeouts bound a wait, never how long a lock is held (owner's S4S5 decision; plan v1.2 D1).

``lock_timeout`` bounds the wait to acquire a lock; ``statement_timeout`` bounds one statement. Neither bounds the time
a transaction holds a lock (between statements, during the commit, or while its process is suspended), and neither
does the in-memory per-account lock. No docstring and no page may say otherwise.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
FORBIDDEN = re.compile(
    r"(?:dé)?tenu\s+au\s+plus|(?:held|holds?)\s+(?:for\s+)?at\s+most|garanti\w*\s+(?:la\s+)?durée\s+(?:totale\s+)?de\s+"
    r"détention|bounds?\s+(?:the\s+)?(?:lock\s+)?hold(?:ing)?\s+time",
    re.IGNORECASE,
)


def texts() -> list[Path]:
    paths = [*(ROOT / "src" / "traderia").rglob("*.py"), *(ROOT / "docs").rglob("*.md")]
    paths += (ROOT / "src" / "traderia" / "storage" / "db" / "migrations" / "versions").glob("*.py")
    return sorted(set(paths))


def test_no_text_presents_a_timeout_as_a_bound_on_lock_holding() -> None:
    found = [
        f"{path.relative_to(ROOT)}: {match.group(0)}"
        for path in texts()
        for match in FORBIDDEN.finditer(path.read_text(encoding="utf-8"))
    ]
    assert found == []


def test_the_exit_journal_says_that_its_timeouts_bound_a_wait_only() -> None:
    source = (ROOT / "src" / "traderia" / "control" / "exit_store_pg.py").read_text(encoding="utf-8")
    assert "lock_timeout" in source and "statement_timeout" in source
    assert re.search(r"attente", source), "the module says what the timeouts bound: a wait"
    assert re.search(r"ne\s+borne\w*\s+pas\s+la\s+durée", source), "and what they do not bound: the holding"


@pytest.mark.parametrize(
    "sentence",
    [
        "le verrou du compte est donc tenu au plus quelques secondes",
        "the lock is held at most five seconds",
        "lock_timeout garantit la durée totale de détention",
    ],
)
def test_the_guard_catches_the_wording_it_forbids(sentence: str) -> None:
    assert FORBIDDEN.search(sentence)
