"""La base vue de l'émetteur, quand le texte d'une fermeture signée est abîmé. Rien n'est lu dans une vraie base.

Répond comme la requête de ``ContractStore.position_closes`` : les fermetures de la position demandée, et **toute ligne
abîmée du compte**, quelle que soit la position qu'elle visait. Un texte intact que le contrat refuse, lui, ne vient que
pour sa position. Les requêtes elles-mêmes sont essayées en CI, dans ``tests/integration/test_pg_damaged_close_line.py``
et ``test_pg_lost_closes.py``.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from traderia.core.contracts import ManagementCommand
from traderia.core.contracts.enums import ManagementAction
from traderia.storage.db.records import DamagedClose

CLOSES = (ManagementAction.CLOSE, ManagementAction.PARTIAL_CLOSE)


class SomeDamaged:
    """``sound`` : la base des essais voisins. ``damaged`` : les commandes dont le texte ne se lit plus. ``refused`` :
    celles dont le texte est intact, mais que le contrat refuse."""

    def __init__(self, sound: Any) -> None:
        self.sound = sound
        self.damaged: set[UUID] = set()
        self.refused: set[UUID] = set()
        self.other_symbol: str | None = None  # ce que dit la colonne d'une ligne abîmée, si elle ment aussi

    def put(self, item: Any, *, connection: Any) -> None:
        self.sound.put(item, connection=connection)

    def position_tickets(self, *args: Any, **kwargs: Any) -> Any:
        return self.sound.position_tickets(*args, **kwargs)

    def position_closes(
        self, account_ref: str, position_ticket: int, *, connection: Any
    ) -> tuple[ManagementCommand | DamagedClose, ...]:
        closes = self.sound.position_closes(account_ref, position_ticket, connection=connection)
        its_own = {one.command_id for one in closes}
        return (
            *(one for one in closes if one.command_id not in self.damaged | self.refused),
            *(one for one in self.damaged_closes(account_ref) if one.command_id in self.damaged | its_own),
        )

    def damaged_closes(self, account_ref: str) -> tuple[DamagedClose, ...]:
        return tuple(
            DamagedClose(
                command_id=one.command_id,
                account_ref=account_ref,
                symbol=self.other_symbol or one.symbol,
                expires_at=one.expires_at,
                only_from_its_position=one.command_id in self.refused,
            )
            for one in self.sound.stored
            if one.command_id in self.damaged | self.refused and one.account_ref == account_ref and one.action in CLOSES
        )
