"""Ce que l'audit dit encore d'une fermeture dont le texte signé est abîmé (``storage.db.lost_closes``).

La ligne abîmée et l'audit doivent dire la même chose, et l'audit doit être intact. Sinon, aucune réponse : la position
visée ne se devine pas.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError
from structlog.testing import capture_logs

from tests.factories import NOW
from tests.lost_close_support import audit_lines
from tests.unit.test_runtime_xm_failures import CUT, LOCK_WAITED, STATEMENT_CUT
from traderia.core.contracts import AuditEvent
from traderia.core.ids import uuid7
from traderia.core.ports import FixedClock
from traderia.core.signing import chain_hash
from traderia.storage.audit import AuditLog
from traderia.storage.chained_log import ChainIntegrityError, record_hash
from traderia.storage.db.lost_closes import AuditLine, CommandLine, LostClose, PgLostCloses, lost_close

pytestmark = pytest.mark.unit

ACCOUNT, SYMBOL, POSITION = "xm-demo-a", "TESTFX", 501
ISSUED = "management_command.issued"


class Desk:
    """Une fermeture émise, et un audit qui parle aussi d'autre chose."""

    def __init__(self, tmp_path: Path) -> None:
        self.path, self.command_id = tmp_path / "audit.jsonl", uuid7()
        self.clock = FixedClock(NOW)
        self.log = AuditLog(self.path, self.clock, actor="control")
        self.line = CommandLine(account_ref=ACCOUNT, action="CLOSE", symbol=SYMBOL)
        self.issued(uuid7())
        self.clock.advance(60)

    @staticmethod
    def payload(command: UUID, **over: Any) -> dict[str, Any]:
        whole = {
            "command_id": str(command),
            "account_ref": ACCOUNT,
            "mode": "DEMO",
            "reason": "MISSING_STOP",
            "action": "CLOSE",
            "position_ticket": POSITION,
            "key_id": "essai",
        }
        return {name: value for name, value in (whole | over).items() if value is not None}

    def issued(self, command: UUID, **over: Any) -> None:
        self.log.record("ORDER", ISSUED, subject_id=str(command), payload=self.payload(command, **over))

    def lines(self) -> list[AuditLine]:
        return audit_lines(self.path, self.command_id)

    def found(self) -> LostClose | None:
        return lost_close(self.command_id, self.line, self.lines())


@pytest.fixture
def desk(tmp_path: Path) -> Desk:
    return Desk(tmp_path)


def test_the_audit_gives_the_position_and_its_own_date(desk: Desk) -> None:
    desk.issued(desk.command_id)
    desk.clock.advance(60)
    desk.issued(uuid7(), position_ticket=POSITION + 1)
    assert desk.found() == LostClose(
        account_ref=ACCOUNT, symbol=SYMBOL, position_ticket=POSITION, issued_at=NOW + timedelta(seconds=60)
    )


def test_a_partial_close_is_found_too(desk: Desk) -> None:
    desk.issued(desk.command_id, action="PARTIAL_CLOSE")
    desk.line = desk.line._replace(action="PARTIAL_CLOSE")
    assert desk.found() is not None


def test_another_event_that_names_the_close_changes_nothing(desk: Desk) -> None:
    desk.issued(desk.command_id)
    desk.log.record("ORDER", "order.settled", subject_id=str(desk.command_id), payload={"position_ticket": 7})
    desk.log.record("ORDER", ISSUED, subject_id=str(uuid7()), payload={"after": str(desk.command_id)})
    found = desk.found()
    assert found is not None and found.position_ticket == POSITION


# --- la ligne et l'audit ne disent pas la même chose ------------------------------------------------------------------


def _never_told(desk: Desk) -> None:
    pass


def _told_twice(desk: Desk) -> None:
    desk.issued(desk.command_id)
    desk.issued(desk.command_id)


def _another_account_in_the_audit(desk: Desk) -> None:
    desk.issued(desk.command_id, account_ref="xm-demo-b")


def _another_command_in_the_payload(desk: Desk) -> None:
    desk.issued(desk.command_id, command_id=str(uuid7()))


def _another_action_in_the_audit(desk: Desk) -> None:
    desk.issued(desk.command_id, action="PARTIAL_CLOSE")


def _not_a_close(desk: Desk) -> None:
    desk.issued(desk.command_id, action="MODIFY_STOP")
    desk.line = desk.line._replace(action="MODIFY_STOP")


def _without_a_position(desk: Desk) -> None:
    desk.issued(desk.command_id, position_ticket=None, order_ticket=601)


CONTRADICTIONS: tuple[Callable[[Desk], None], ...] = (
    _never_told,
    _told_twice,
    _another_account_in_the_audit,
    _another_command_in_the_payload,
    _another_action_in_the_audit,
    _not_a_close,
    _without_a_position,
)


@pytest.mark.parametrize("written", CONTRADICTIONS, ids=[one.__name__.strip("_") for one in CONTRADICTIONS])
def test_a_contradiction_gives_no_answer(desk: Desk, written: Callable[[Desk], None]) -> None:
    written(desk)
    assert desk.found() is None


# --- l'audit abîmé aussi ----------------------------------------------------------------------------------------------


def _aimed_elsewhere(line: AuditLine) -> dict[str, Any]:
    body: dict[str, Any] = json.loads(line.body_json)
    body["payload"]["position_ticket"] = POSITION + 1
    return body


def test_an_event_changed_after_the_fact_is_never_believed(desk: Desk) -> None:
    desk.issued(desk.command_id)
    [line] = desk.lines()
    changed = line._replace(body_json=json.dumps(_aimed_elsewhere(line)))
    with pytest.raises(ChainIntegrityError):
        lost_close(desk.command_id, desk.line, [changed])


@pytest.mark.parametrize("kept", ["celle-de-la-ligne", "celle-de-l-evenement"])
def test_each_of_the_two_prints_is_enough_to_refuse(desk: Desk, kept: str) -> None:
    """Celui qui change le corps et refait une seule des deux empreintes est vu par l'autre."""
    desk.issued(desk.command_id)
    [line] = desk.lines()
    body = _aimed_elsewhere(line)
    if kept == "celle-de-la-ligne":  # celle de l'événement est refaite
        event = AuditEvent.model_validate(body)
        body = event.model_copy(update={"hash": chain_hash(event)}).model_dump(mode="json")
        changed = line._replace(body_json=json.dumps(body))
    else:
        changed = line._replace(body_json=json.dumps(body), hash=record_hash(line.seq, line.prev_hash, body))
    with pytest.raises(ChainIntegrityError):
        lost_close(desk.command_id, desk.line, [changed])


@pytest.mark.parametrize("text", ["", "{", "[]", "{}"], ids=["vide", "coupe", "liste", "objet-vide"])
def test_an_unreadable_event_is_an_error_and_never_an_absence(desk: Desk, text: str) -> None:
    """``PgLostCloses`` en fait un doute, qu'il écrit au journal."""
    desk.issued(desk.command_id)
    [line] = desk.lines()
    with pytest.raises(ValueError):
        lost_close(desk.command_id, desk.line, [line._replace(body_json=text)])


# --- la lecture en base -----------------------------------------------------------------------------------------------


class Base:
    """Une base qui rend la ligne de la commande, puis les lignes d'audit ; ``failure`` : elle échoue au lieu de rendre
    l'audit. Les deux requêtes se jouent en CI (``tests/integration/test_pg_lost_closes.py``)."""

    def __init__(self, desk: Desk) -> None:
        self.line: CommandLine | None = desk.line
        self.events = desk.lines()
        self.failure: Exception | None = None
        self.asked = 0

    @contextmanager
    def connect(self) -> Iterator[Base]:
        yield self

    def execute(self, *_asked: Any) -> Base:
        self.asked += 1
        if self.asked > 1 and self.failure is not None:
            raise self.failure
        return self

    def one_or_none(self) -> CommandLine | None:
        return self.line

    def all(self) -> list[AuditLine]:
        return self.events


@pytest.fixture
def base(desk: Desk) -> Base:
    desk.issued(desk.command_id)
    return Base(desk)


def read(base: Base, desk: Desk) -> LostClose | None:
    return PgLostCloses(cast(Engine, base))(desk.command_id)


def test_the_two_readings_make_the_answer(base: Base, desk: Desk) -> None:
    assert read(base, desk) == desk.found() is not None and base.asked == 2


def test_a_command_the_base_does_not_know_never_reads_the_audit(base: Base, desk: Desk) -> None:
    base.line = None
    assert read(base, desk) is None and base.asked == 1


@pytest.mark.parametrize("failure", [STATEMENT_CUT, LOCK_WAITED], ids=["trop-longue", "verrou"])
def test_a_reading_that_the_base_cuts_is_a_doubt_and_is_written(
    base: Base, desk: Desk, failure: OperationalError
) -> None:
    """Une panne ici ferait passer les sorties pour « non examinées », et le gardien fermerait tout le compte."""
    base.failure = failure
    with capture_logs() as logs:
        assert read(base, desk) is None
    assert [(line["event"], line["log_level"]) for line in logs] == [("lost_closes.audit_unusable", "error")]


def test_a_base_that_no_longer_answers_is_never_a_doubt(base: Base, desk: Desk) -> None:
    base.failure = CUT
    with pytest.raises(OperationalError):
        read(base, desk)


@pytest.mark.parametrize("text", ["{", "{}"], ids=["illisible", "refuse-par-le-contrat"])
def test_an_audit_that_cannot_be_used_is_a_doubt_and_is_written(base: Base, desk: Desk, text: str) -> None:
    base.events = [line._replace(body_json=text) for line in base.events]
    with capture_logs() as logs:
        assert read(base, desk) is None
    assert [line["event"] for line in logs] == ["lost_closes.audit_unusable"]


def test_an_audit_that_was_changed_is_a_doubt_and_is_written(base: Base, desk: Desk) -> None:
    base.events = [line._replace(body_json=json.dumps(_aimed_elsewhere(line))) for line in base.events]
    with capture_logs() as logs:
        assert read(base, desk) is None
    assert [line["event"] for line in logs] == ["lost_closes.audit_unusable"]
