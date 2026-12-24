"""Vérification indépendante d'un flux chaîné lu par l'API (jalon 4.2), partagée par ``/integrity``, ``/mandates`` et
``/risk`` : mêmes empreintes que ``traderia.storage.db.streams``, recalculées sur les lignes lues."""

from __future__ import annotations

import json
from collections.abc import Sequence

from traderia.api import read as r
from traderia.api.schemas import ChainState
from traderia.core.signing import CanonicalizationError
from traderia.storage.chained_log import GENESIS, record_hash


def verify_chain(rows: Sequence[r.ChainRow], count: int) -> ChainState:  # noqa: PLR0911 - un refus par écart
    """Recalcule les empreintes et le chaînage d'un flux complet, comme ``traderia.storage.db.streams``. Un corps retenu
    par la base garde son chaînage vérifié, mais son empreinte ne se recalcule pas : flux jamais « vérifié »."""
    if len(rows) != count:
        return ChainState.BROKEN
    prev, withheld = GENESIS, False
    for position, row in enumerate(rows):
        if row.seq != position or row.prev_hash != prev:
            return ChainState.BROKEN
        prev = row.hash
        if row.body_json is None:
            withheld = True
            continue
        try:
            body = json.loads(row.body_json)
        except ValueError:
            return ChainState.BROKEN
        if not isinstance(body, dict):
            return ChainState.BROKEN
        try:
            if record_hash(row.seq, row.prev_hash, body) != row.hash:
                return ChainState.BROKEN
        except CanonicalizationError:
            return ChainState.BROKEN
    return ChainState.WITHHELD if withheld else ChainState.VERIFIED


__all__ = ["verify_chain"]
