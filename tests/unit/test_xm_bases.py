"""Les deux connexions du service XM, chacune dans son objet : ce qu'elles vérifient, et ce que la base dit d'une
position peut-être ouverte (ADR 0058, § 2 et 7).

Aucune base ici : chaque lecture est remplacée. Les vraies se prouvent dans ``tests/integration/test_pg_xm_start.py``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy.exc import OperationalError
from structlog.testing import capture_logs

from tests.control_path_support import MAGIC, RING
from tests.factories import NOW
from tests.simulation_support import SESSION, session_account
from traderia.control.exit_book import ExitBookError, ExitOpened, ExitStoreError
from traderia.control.kill_switch import KillSwitch
from traderia.core.contracts.enums import CommandStatus, ManagementReason
from traderia.core.ports import FixedClock
from traderia.runtime import xm_bases
from traderia.runtime.xm_bases import ControlBase, ExecutionBase
from traderia.runtime.xm_scope import CONTROL_ROLE, EXECUTION_ROLE
from traderia.runtime.xm_stores import LimitedEngine
from traderia.storage.db.command_journal import CommandJournalError
from traderia.storage.db.records import RecordError
from traderia.storage.db.simulation import LONGEST_WAITS, SimulationDatabaseRefusedError, reread_limits

pytestmark = pytest.mark.unit

ENGINE = cast(LimitedEngine, object())
CLOCK = FixedClock(NOW)
OTHER = "sim-s02"


@dataclass
class Base:
    """Ce que la base répond. ``broken`` : la lecture qui échoue, et son erreur."""

    positions: int = 0
    seen_at: datetime | None = NOW
    due: tuple[str, ...] = ()  # comptes d'une fermeture due
    entries: tuple[CommandStatus, ...] = ()
    broken: dict[str, Exception] = field(default_factory=dict)
    asked: list[str] = field(default_factory=list)
    wanted: list[Mapping[str, timedelta]] = field(default_factory=list)

    def reads(self, what: str) -> None:
        self.asked.append(what)
        if what in self.broken:
            raise self.broken[what]

    def has_limits(self, _engine: object, *, longest: Mapping[str, timedelta]) -> None:
        self.wanted.append(longest)
        self.reads("attentes" if longest == LONGEST_WAITS else "limites")

    def last_snapshot(self, account_ref: str) -> Any:
        assert account_ref == SESSION
        self.reads("photographie")
        if self.seen_at is None:
            return None
        return SimpleNamespace(positions=(object(),) * self.positions, captured_at=self.seen_at)

    def of_the_account(self, account_ref: str) -> Any:
        assert account_ref == SESSION
        self.reads("entrées")
        noted = NOW - timedelta(seconds=1)
        return tuple(SimpleNamespace(status=status, noted_at=noted) for status in self.entries)

    def read_after(self, after: int) -> Any:
        self.reads("fermetures")
        opened = [
            ExitOpened(account_ref=ref, position_ticket=number, reason=ManagementReason.RISK_ENGINE, at=NOW)
            for number, ref in enumerate(self.due, 1)
        ]
        return tuple((number, one) for number, one in enumerate(opened, 1) if number > after)


@pytest.fixture
def base(monkeypatch: pytest.MonkeyPatch) -> Base:
    made = Base()
    monkeypatch.setattr(xm_bases, "require_service_limits", made.has_limits)
    monkeypatch.setattr(xm_bases, "require_code_version", lambda _engine: made.reads("version"))
    monkeypatch.setattr(xm_bases, "SimulationRecords", lambda _engine: made)
    monkeypatch.setattr(xm_bases, "PgCommandStates", lambda _engine: SimpleNamespace(entries=made.of_the_account))
    monkeypatch.setattr(xm_bases, "exit_journal", lambda _engine: made)
    return made


def knows_open() -> bool:
    return ControlBase(engine=ENGINE, stop_accounts=(SESSION,)).knows_open(SESSION)


def shows_a_position(base: Base) -> None:
    base.positions = 1


def owes_a_close(base: Base) -> None:
    base.due = (SESSION,)


def sent_an_entry(base: Base) -> None:
    base.entries = (CommandStatus.UNKNOWN,)


SIGNS: list[Callable[[Base], None]] = [shows_a_position, owes_a_close, sent_an_entry]
READINGS = ["photographie", "fermetures", "entrées"]


@pytest.mark.parametrize("sign", SIGNS)
def test_one_sign_alone_is_enough(base: Base, sign: Callable[[Base], None]) -> None:
    sign(base)
    assert knows_open()


def test_a_base_that_shows_nothing_affirms_nothing(base: Base) -> None:
    base.due = (OTHER,)  # la fermeture d'un autre compte
    base.entries = (CommandStatus.FILLED, CommandStatus.REJECTED)  # exécutée avant la dernière photographie
    with capture_logs() as logs:
        assert not knows_open()
    assert logs == []


def test_an_execution_never_photographed_may_be_open(base: Base) -> None:
    base.seen_at, base.entries = None, (CommandStatus.FILLED,)
    assert knows_open()


@pytest.mark.parametrize("sign", SIGNS)
@pytest.mark.parametrize("silent", READINGS)
def test_a_reading_in_failure_never_hides_another_sign(base: Base, sign: Callable[[Base], None], silent: str) -> None:
    sign(base)
    base.broken = {silent: RecordError("texte qui ne se dit pas")}
    own = dict(zip(SIGNS, READINGS, strict=True))[sign]
    assert knows_open() is (own != silent)


def test_an_unread_photograph_ends_no_position(base: Base) -> None:
    """Une photographie prise après l'exécution dirait la position finie. Illisible, elle ne dit rien."""
    base.entries, base.broken = (CommandStatus.FILLED,), {"photographie": RecordError()}
    assert knows_open()


@pytest.mark.parametrize(
    "error",
    [
        OperationalError("SELECT 1", {}, Exception("secret")),
        RecordError("secret"),
        ExitStoreError("secret"),
        ExitBookError("secret"),
        CommandJournalError("secret"),
    ],
    ids=lambda error: type(error).__name__,
)
def test_a_silent_base_is_told_by_its_type_and_never_as_an_alert(base: Base, error: Exception) -> None:
    base.broken = dict.fromkeys(READINGS, error)
    with capture_logs() as logs:
        assert not knows_open()
    assert [line["event"] for line in logs] == ["runtime.xm_open_positions_unread"] * 3
    assert {line["log_level"] for line in logs} == {"warning"}
    assert "secret" not in str(logs) and {line["error_type"] for line in logs} == {type(error).__name__}


def test_a_connection_without_its_limits_is_never_read(base: Base) -> None:
    """Une base occupée retiendrait l'écran du refus, sans fin."""
    shows_a_position(base)
    base.broken = {"attentes": SimulationDatabaseRefusedError(("lock_timeout",))}
    assert not knows_open()
    assert base.asked == ["attentes"]


def test_a_missing_idle_limit_does_not_silence_the_screen(base: Base) -> None:
    """Le service refuse pour elle, et l'écran dit quand même la position que la base connaît."""
    shows_a_position(base)
    base.broken = {"limites": SimulationDatabaseRefusedError(("idle_in_transaction_session_timeout",))}
    assert knows_open()


def test_an_unforeseen_failure_is_not_swallowed(base: Base) -> None:
    base.broken = {"photographie": LookupError()}
    with pytest.raises(LookupError):
        knows_open()


def test_the_control_side_reads_the_version_and_both_sides_their_limits(base: Base) -> None:
    ControlBase(engine=ENGINE, stop_accounts=(SESSION,)).require()
    assert base.asked == ["version", "limites"]
    ExecutionBase(engine=ENGINE).require()
    assert base.asked == ["version", "limites", "limites"]
    assert base.wanted == [reread_limits(CONTROL_ROLE), reread_limits(EXECUTION_ROLE)]


def test_the_sides_are_built_on_their_own_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    given: dict[str, Any] = {}
    monkeypatch.setattr(xm_bases, "control_side", lambda engine, **over: given.update(control=(engine, over)))
    monkeypatch.setattr(xm_bases, "execution_side", lambda engine, **over: given.update(execution=(engine, over)))
    switch, account, theirs = cast(KillSwitch, object()), session_account(), cast(LimitedEngine, object())
    ControlBase(engine=ENGINE, stop_accounts=(SESSION, OTHER)).side(
        account=account, magic=MAGIC, keyring=RING, kill_switch=switch, clock=CLOCK
    )
    ExecutionBase(engine=theirs).side(account_ref=SESSION, clock=CLOCK)
    engine, over = given["control"]
    assert engine is ENGINE and over == {
        "account": account,
        "magic": MAGIC,
        "keyring": RING,
        "kill_switch": switch,
        "stop_accounts": (SESSION, OTHER),  # tous : la base ne garde qu'un état pour eux tous
        "clock": CLOCK,
    }
    assert given["execution"] == (theirs, {"account_ref": SESSION, "terminal_ref": SESSION, "clock": CLOCK})
