"""Contrôle de couverture des branches des composants critiques (docs/TESTING.md §2) : 95 % au moins sur
``traderia.control`` et sur la machine à états de la passerelle (``traderia.mt5.gateway``).

Lit le rapport JSON de coverage (``pytest --cov --cov-report=json``). Tant qu'un composant critique ne contient aucune
instruction (avant son jalon), le contrôle le signale comme « en attente » sans échouer ; dès qu'il contient du code,
tout manque fait échouer la CI. Ce seuil ne s'abaisse pas (CLAUDE.md, règle 11).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Final

THRESHOLD: Final = 95.0
CRITICAL_PREFIXES: Final = ("src/traderia/control/", "src/traderia/mt5/gateway")


def critical_branch_coverage(report: dict[str, Any]) -> dict[str, tuple[int, int]]:
    """Branches couvertes et totales par préfixe critique."""
    files: dict[str, Any] = report.get("files", {})
    totals = {prefix: (0, 0) for prefix in CRITICAL_PREFIXES}
    for name, data in files.items():
        path = str(name).replace("\\", "/")
        summary = data.get("summary", {})
        for prefix in CRITICAL_PREFIXES:
            if path.startswith(prefix):
                covered, total = totals[prefix]
                totals[prefix] = (
                    covered + int(summary.get("covered_branches", 0)),
                    total + int(summary.get("num_branches", 0)),
                )
    return totals


def main(argv: list[str]) -> int:
    report = json.loads(Path(argv[1] if len(argv) > 1 else "coverage.json").read_text(encoding="utf-8"))
    status = 0
    for prefix, (covered, total) in critical_branch_coverage(report).items():
        if total == 0:
            print(f"{prefix}: no branch yet (pending until its milestone)")
            continue
        pct = 100.0 * covered / total
        ok = pct >= THRESHOLD
        print(f"{prefix}: {pct:.1f}% of {total} branches ({'ok' if ok else f'below {THRESHOLD}%'})")
        status |= 0 if ok else 1
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv))
