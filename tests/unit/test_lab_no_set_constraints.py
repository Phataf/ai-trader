"""Garde statique (migration 0006) : aucun code du projet ne change le moment des contraintes différées.

``SET CONSTRAINTS ... IMMEDIATE`` ferait poser la marque de visibilité avant la fin de la transaction. La barrière de
validation reste sûre (verrou partagé gardé jusqu'à la validation, test (f) de ``test_lab_visibility.py``), mais les
lectures attendraient la fin de la transaction : ce cas reste réservé à ce test d'intégration.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATTERN = re.compile(r"SET\s+CONSTRAINTS", re.IGNORECASE)
ALLOWED = {Path("tests/integration/test_lab_visibility.py"), Path("tests/unit/test_lab_no_set_constraints.py")}


def test_no_code_sets_constraint_timing() -> None:
    offenders = [
        path.relative_to(ROOT).as_posix()
        for folder in ("src", "scripts", "tests", "mql5", "ops")
        if (ROOT / folder).exists()
        for path in (ROOT / folder).rglob("*")
        if path.is_file()
        and path.suffix in {".py", ".sql", ".mq5", ".ps1", ".sh"}
        and path.relative_to(ROOT) not in ALLOWED
        and PATTERN.search(path.read_text(encoding="utf-8", errors="replace"))
    ]
    assert offenders == []
