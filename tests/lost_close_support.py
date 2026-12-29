"""L'audit relu comme ``PgLostCloses`` le lit : les lignes qui citent une commande, avec leurs empreintes.

Le fichier d'audit porte la même suite que la table : même corps, mêmes empreintes. La requête, elle, est essayée en CI
(``tests/integration/test_pg_lost_closes.py``). Rien n'est lu dans une vraie base.
"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

from traderia.storage.chained_log import ChainedLog
from traderia.storage.db.lost_closes import AuditLine


def audit_lines(path: Path, command_id: UUID) -> list[AuditLine]:
    lines = [
        AuditLine(seq=one.seq, prev_hash=one.prev, hash=one.hash, body_json=json.dumps(dict(one.body)))
        for one in ChainedLog(path).read()
    ]
    return [line for line in lines if str(command_id) in line.body_json]
