"""Enfant du test « valeur brute » de HISTO-XM : mise en forme de trois barres inventées, sous le fuseau que le parent
fixe par la variable ``TZ``. ``python -m tests.histo_format_child`` écrit un JSON : la sentinelle (``fromtimestamp(0)``
sans fuseau, qui montre le fuseau réellement en vigueur), les octets du CSV et les deux bornes.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime

from tests.unit.test_mt5_histo_launch import rows
from traderia.mt5.histo_launch import format_bars


def main() -> int:
    table = format_bars(rows(900), digits=5)
    found = {
        "sentinel": datetime.fromtimestamp(0).isoformat(),  # noqa: DTZ006 - le fuseau du poste est ce qu'on montre
        "csv": table.content.decode("utf-8"),
        "first_bar": table.first_bar,
        "last_bar": table.last_bar,
    }
    sys.stdout.write(json.dumps(found))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
