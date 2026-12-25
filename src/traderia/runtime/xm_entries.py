"""Ce que la base sait des entrées d'un compte XM, pour juger les positions sans stop (``control.unprotected``).

- **Trois lectures** : les entrées signées et leurs numéros d'ordre, puis l'état de chacune, puis ce que le compte
  portait avant l'envoi. Les commandes d'abord : une entrée connue a donc toujours un état.
- **La liste d'avant l'envoi** ne sert qu'à une entrée sans issue, ou exécutée sans numéro : elle ne se relit pas pour
  les autres. Absente, elle reste ``None``. Une liste absente n'est pas une liste vide.
- **Le stop confirmé** est celui de l'ordre exécuté. Ce service ne déplace aucun stop ; avant le premier qui en déplace
  un, le dernier déplacement accepté devra le remplacer ici.
- **Une lecture en échec se propage** : aucune liste partielle. ``xm_reading`` dit alors « entrées illisibles ».
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from uuid import UUID

from traderia.control.unprotected import EntryRecord
from traderia.core.contracts.enums import CommandStatus
from traderia.storage.db.command_journal import CommandState
from traderia.storage.db.records import RecordIntegrityError
from traderia.storage.db.signed_entries import SignedEntryRecord


class EntryRecords:
    def __init__(
        self,
        account_ref: str,
        *,
        signed: Callable[[str], tuple[SignedEntryRecord, ...]],
        states: Callable[[str], tuple[CommandState, ...]],
        numbers_before: Callable[[Iterable[UUID]], Mapping[UUID, frozenset[int] | None]],
    ) -> None:
        """``signed`` : ``PgSignedEntries``. ``states`` : ``PgCommandStates.entries``, qui refuse une suite abîmée.
        ``numbers_before`` : ``PgCommandJournal.numbers_before``."""
        self._ref = account_ref
        self._signed = signed
        self._states = states
        self._numbers_before = numbers_before

    def __call__(self) -> tuple[EntryRecord, ...]:
        signed = self._signed(self._ref)
        statuses = {state.command_id: state.status for state in self._states(self._ref)}
        if any(one.command_id not in statuses for one in signed):
            raise RecordIntegrityError("order_commands : entrée sans état au journal")
        bare = [_record(one, statuses[one.command_id], None) for one in signed]
        wanted = [
            one.command_id
            for one, record in zip(signed, bare, strict=True)
            if record.unsettled or (record.executed and not record.numbers)
        ]
        if not wanted:
            return tuple(bare)
        before = self._numbers_before(wanted)
        return tuple(_record(one, statuses[one.command_id], before.get(one.command_id)) for one in signed)


def _record(one: SignedEntryRecord, status: CommandStatus, before: frozenset[int] | None) -> EntryRecord:
    record = EntryRecord(
        symbol=one.symbol,
        side=one.side,
        status=status,
        numbers=one.order_tickets,
        volume=one.volume_lots,
        numbers_before=before,
        confirmed_stop=one.stop_loss,
    )
    return record if record.executed else replace(record, confirmed_stop=None)


__all__ = ["EntryRecords"]
