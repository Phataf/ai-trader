"""Journal des sorties sur PostgreSQL (jalon 1.7.3, lot S4) : port ``ExitDutyStore``, tables de la migration 0017.

- **Continuité** : le numéro est donné par ``tia.exit_journal_append`` sous le verrou de la ligne de tête
  (``tia.exit_journal_head``), dans la transaction d'insertion : 1, 2, 3… sans trou ni doublon, dans l'ordre où les
  ajouts deviennent lisibles. Une transaction annulée rend la tête : aucun trou.
- **Intégralité** : une relecture est une seule transaction en lecture répétable, en lecture seule ; elle lit la tête
  et les lignes, et refuse (``ExitStoreError``) une queue tronquée, un trou, un doublon ou un événement illisible. Si
  l'événement illisible est d'un compte certain, ``read_after`` le rend comme ``UnreadLine`` : le carnet d'un autre
  compte s'en passe, celui du compte refuse. ``events`` le refuse toujours.
- **Identité** : chaque ligne porte le compte en colonne, et l'événement le porte aussi ; une discordance est refusée,
  comme un corps qui ne nomme pas son compte.
- **Idempotence** : un ajout est reconnu par son ``event_id`` (unique en base). Réécrire le même événement rend son
  numéro sans rien ajouter ; le même identifiant avec un autre contenu est refusé.
- **Droits** : ``tia_control`` écrit par la fonction seule ; ``tia_exec`` et ``tia_control`` lisent ; personne ne
  modifie ni n'efface une ligne.

**Un programme figé ne retient aucune fermeture d'un autre.** Un ajout est **une** instruction, que la base valide
elle-même : le verrou de tête est rendu avant que le programme reçoive la réponse. L'attente de ce verrou est bornée
dans la même instruction ; sa durée totale l'est par le réglage de la connexion.

**Délais.** ``lock_timeout`` borne l'attente d'**acquisition** d'un verrou. ``statement_timeout`` borne la durée d'une
instruction de **relecture** ; un ajout garde celui de sa connexion. Ils ne bornent pas la durée pendant laquelle une
**autre** transaction, écrite autrement, détiendrait le verrou de tête. Une écriture en attente échoue en temps borné,
avec ``ExitStoreError`` ; la sortie reste alors due et les entrées refusées. Rien de plus.

Toute erreur de la base devient ``ExitStoreError`` : l'appelant n'a pas à attraper d'autre erreur. Une écriture dont
l'issue est inconnue (connexion perdue pendant la validation) lève aussi ; la reprise réécrit le même événement.

Aucune exécution sur une base persistante : la migration n'est appliquée qu'aux bases jetables de la CI.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any, Final
from uuid import UUID

from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from traderia.control.exit_book import (
    CommandIssued,
    ExitDone,
    ExitEvent,
    ExitOpened,
    ExitStoreError,
    ReasonAdded,
    UnreadLine,
)
from traderia.core.contracts.enums import ManagementReason

DEFAULT_LOCK_TIMEOUT: Final = timedelta(seconds=2)
DEFAULT_STATEMENT_TIMEOUT: Final = timedelta(seconds=5)

# La limite d'abord, lue par la condition : elle vaut avant l'appel, et pour cette seule instruction.
_APPEND = text(
    "WITH limits AS MATERIALIZED (SELECT set_config('lock_timeout', :lock_ms, true) AS lock_timeout) "
    "SELECT tia.exit_journal_append(:event_id, :account_ref, :kind, CAST(:body AS jsonb)) "
    "FROM limits WHERE limits.lock_timeout IS NOT NULL"
)
_HEAD = text("SELECT last_seq FROM tia.exit_journal_head WHERE id = 1")
_ROWS = text("SELECT seq, event_id, account_ref, kind, body FROM tia.exit_journal WHERE seq > :after ORDER BY seq")


class PgExitDutyStore:
    """Journal des sorties en base ; un moteur connecté sous ``tia_control`` (écriture) ou ``tia_exec`` (lecture)."""

    def __init__(
        self,
        engine: Engine,
        *,
        lock_timeout: timedelta = DEFAULT_LOCK_TIMEOUT,
        statement_timeout: timedelta = DEFAULT_STATEMENT_TIMEOUT,
    ) -> None:
        self._engine = engine
        self._lock_ms = _milliseconds(lock_timeout)
        self._statement_ms = _milliseconds(statement_timeout)

    def append(self, event: ExitEvent) -> int:
        kind, body = encode(event)
        try:
            with self._engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
                number = connection.execute(
                    _APPEND,
                    {
                        "lock_ms": str(self._lock_ms),
                        "event_id": event.event_id,
                        "account_ref": event.account_ref,
                        "kind": kind,
                        "body": body,
                    },
                ).scalar_one()
        except SQLAlchemyError as error:
            raise ExitStoreError("écriture du journal des sorties impossible") from error
        return int(number)

    def read_after(self, after: int) -> tuple[tuple[int, ExitEvent | UnreadLine], ...]:
        try:
            with self._engine.connect() as connection, connection.begin():
                connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
                self._limits(connection)
                head = connection.execute(_HEAD).scalar_one()
                rows = connection.execute(_ROWS, {"after": after}).all()
        except SQLAlchemyError as error:
            raise ExitStoreError("lecture du journal des sorties impossible") from error
        return _complete(int(head), after, rows)

    def events(self) -> tuple[ExitEvent, ...]:
        read: list[ExitEvent] = []
        for _, event in self.read_after(0):
            if isinstance(event, UnreadLine):
                raise ExitStoreError("événement du journal des sorties illisible")
            read.append(event)
        return tuple(read)

    def _limits(self, connection: Any) -> None:
        connection.execute(text(f"SET LOCAL lock_timeout = {self._lock_ms}"))
        connection.execute(text(f"SET LOCAL statement_timeout = {self._statement_ms}"))


def _milliseconds(delay: timedelta) -> int:
    value = int(delay.total_seconds() * 1000)
    if value < 1:
        raise ValueError("délai d'au moins une milliseconde")
    return value


def _complete(head: int, after: int, rows: Sequence[Any]) -> tuple[tuple[int, ExitEvent | UnreadLine], ...]:
    """Vérifie que les lignes lues après ``after`` sont exactement ``after + 1 .. head``, chacune du même compte que son
    événement."""
    if after < 0:
        raise ExitStoreError("numéro de relecture négatif")
    expected = list(range(after + 1, head + 1))
    numbers = [int(row.seq) for row in rows]
    if numbers != expected:
        raise ExitStoreError("journal des sorties entamé : queue tronquée, trou ou doublon")
    return tuple((int(row.seq), _line(row)) for row in rows)


def _line(row: Any) -> ExitEvent | UnreadLine:
    event: ExitEvent | UnreadLine
    try:
        event = decode(str(row.kind), row.body, event_id=row.event_id)
    except ExitStoreError as error:
        account_ref = _account(row.body)
        if account_ref is None:
            raise ExitStoreError("événement illisible, d'un compte incertain") from error
        event = UnreadLine(account_ref=account_ref)
    if event.account_ref != row.account_ref:
        raise ExitStoreError("compte d'une ligne différent de celui de son événement")
    return event


def _account(body: Any) -> str | None:
    """Le compte que nomme un corps illisible par ailleurs."""
    try:
        return _text((body if isinstance(body, dict) else json.loads(body))["account_ref"])
    except (KeyError, TypeError, ValueError):
        return None


def encode(event: ExitEvent) -> tuple[str, str]:
    """Nature et corps JSON d'un événement ; l'identifiant va dans sa colonne. Corps déterministe : le même événement
    donne le même corps, ce qui rend l'écriture idempotente."""
    body: dict[str, object] = {"account_ref": event.account_ref, "position_ticket": event.position_ticket}
    if event.position_identifier is not None:
        body["position_identifier"] = event.position_identifier  # absent, jamais lu : le corps d'avant, à l'identique
    if isinstance(event, CommandIssued) and event.others:
        body["others"] = sorted(event.others)
    if isinstance(event, ExitOpened | ReasonAdded):
        body["reason"] = event.reason.value
    elif isinstance(event, CommandIssued):
        body["command_id"] = str(event.command_id)
        body["expires_at"] = _instant(event.expires_at)
    else:
        body["positions_read_at"] = _instant(event.positions_read_at)
        body["first_reading_id"] = str(event.first_reading_id)
        body["second_reading_id"] = str(event.second_reading_id)
    body["at"] = _instant(event.at)
    return type(event).__name__, json.dumps(body, sort_keys=True, separators=(",", ":"))


def decode(kind: str, body: Any, *, event_id: Any) -> ExitEvent:
    """Événement relu ; toute forme inattendue lève ``ExitStoreError``."""
    try:
        data = body if isinstance(body, dict) else json.loads(body)
        account_ref, ticket, at = _text(data["account_ref"]), _ticket(data["position_ticket"]), _when(data["at"])
        identifier = event_id if isinstance(event_id, UUID) else UUID(str(event_id))
        noted = data.get("position_identifier")
        position_identifier = None if noted is None else _ticket(noted)
        if kind == "ExitOpened":
            return ExitOpened(
                account_ref=account_ref,
                position_ticket=ticket,
                position_identifier=position_identifier,
                reason=ManagementReason(data["reason"]),
                at=at,
                event_id=identifier,
            )
        if kind == "ReasonAdded":
            return ReasonAdded(
                account_ref=account_ref,
                position_ticket=ticket,
                position_identifier=position_identifier,
                reason=ManagementReason(data["reason"]),
                at=at,
                event_id=identifier,
            )
        if kind == "CommandIssued":
            return CommandIssued(
                account_ref=account_ref,
                position_ticket=ticket,
                position_identifier=position_identifier,
                others=frozenset(_ticket(number) for number in data.get("others", ())),
                command_id=UUID(_text(data["command_id"])),
                expires_at=_when(data["expires_at"]),
                at=at,
                event_id=identifier,
            )
        if kind == "ExitDone":
            return ExitDone(
                account_ref=account_ref,
                position_ticket=ticket,
                position_identifier=position_identifier,
                positions_read_at=_when(data["positions_read_at"]),
                first_reading_id=UUID(_text(data["first_reading_id"])),
                second_reading_id=UUID(_text(data["second_reading_id"])),
                at=at,
                event_id=identifier,
            )
    except (KeyError, TypeError, ValueError) as error:
        raise ExitStoreError("événement du journal des sorties illisible") from error
    raise ExitStoreError("nature d'événement inconnue")


def _instant(moment: datetime) -> str:
    if moment.utcoffset() is None:
        raise ExitStoreError("instant sans fuseau")
    return moment.isoformat()


def _when(value: object) -> datetime:
    moment = datetime.fromisoformat(_text(value))
    if moment.utcoffset() is None:
        raise ValueError("instant sans fuseau")
    return moment


def _text(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise TypeError("texte attendu")
    return value


def _ticket(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise TypeError("ticket entier attendu")
    return value
