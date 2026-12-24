"""Commandes d'une session **simulée**, de la signature à l'envoi.

- le vérificateur de la passerelle accepte le compte de session et refuse la commande d'un autre compte ou d'une autre
  session, dont la clé a disparu ;
- le passage à l'envoi peut porter le constat « signature vérifiée », avec l'identifiant de la clé, car plus personne ne
  peut la recalculer après la fin du processus. Sans ce réglage, le motif écrit ne change pas ;
- une ouverture dont l'audit a échoué n'est jamais remise à l'appelant, donc jamais à la passerelle.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, NoReturn, cast

import pytest
from sqlalchemy import Engine
from structlog.testing import capture_logs

from tests.dispatch_support import ENTRIES, REDUCTIONS, Command, World, entry
from tests.factories import NOW, intent
from tests.fake_broker_support import START
from tests.modification_support import no_previous_modification
from tests.simulation_support import SESSION, scope, session_account
from tests.unit.test_compliance_rules import risk
from tests.unit.test_control_commands import BINDING, RING, SETTINGS, compliance
from traderia.control import issuance
from traderia.control.commands import CommandRefusedError
from traderia.control.issuance import CommandIssuer, OpeningNotAuditedError
from traderia.control.keys import HmacKeyRing
from traderia.control.simulation import ephemeral_keyring
from traderia.core.contracts import TradeIntent
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import FixedClock, SecretValue
from traderia.mt5.command_checks import CommandVerifier
from traderia.mt5.dispatch import Dispatcher
from traderia.mt5.fake_broker import FakeAccount, FakeBroker
from traderia.storage.audit import AuditLog

pytestmark = pytest.mark.unit

ALL = [*ENTRIES, *REDUCTIONS]
ACCOUNT = session_account()


def ours(make: Callable[[], Command], ring: HmacKeyRing, name: str = SESSION) -> Command:
    account = session_account(name)
    return ring.sign(
        make().model_copy(
            update={
                "account_ref": name,
                "expected_login": account.login,
                "expected_server": account.server,
                "key_id": ring.active_key_id,
            }
        )
    )


def verifier(ring: HmacKeyRing) -> CommandVerifier:
    broker = FakeBroker(
        clock=FixedClock(START),
        account=FakeAccount(login=ACCOUNT.login, server=ACCOUNT.server, balance=Decimal(100)),
        symbols=(),
    )
    broker.connect(ACCOUNT.login, ACCOUNT.server, SecretValue("simulation"))
    return CommandVerifier(
        keyring=ring, expected=ACCOUNT, account_info=broker.account_info, terminal_info=broker.terminal_info
    )


# --- vérification avant l'envoi ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("make", ALL)
def test_a_command_of_the_session_passes_the_gateway_checks(make: Callable[[], Command]) -> None:
    ring = ephemeral_keyring(scope())
    assert verifier(ring)(ours(make, ring)) == ()


@pytest.mark.parametrize("make", ALL)
def test_a_command_of_another_session_account_is_refused(make: Callable[[], Command]) -> None:
    ring = ephemeral_keyring(scope())
    assert set(verifier(ring)(ours(make, ring, "sim-s02"))) == {"COMMAND_ACCOUNT_MISMATCH", "COMMAND_LOGIN_MISMATCH"}


@pytest.mark.parametrize("make", ALL)
def test_a_command_signed_at_an_earlier_start_is_refused(make: Callable[[], Command]) -> None:
    """Encore dans ses cinq minutes : c'est la clé disparue qui l'arrête, pas l'échéance."""
    earlier, current = ephemeral_keyring(scope()), ephemeral_keyring(scope())
    assert verifier(current)(ours(make, earlier)) == ("SIGNATURE_INVALID",)


# --- constat écrit avec le passage à l'envoi --------------------------------------------------------------------------


def sent(world: World, **over: Any) -> str:
    """Motif écrit avec le passage à ``SENDING``."""
    dispatcher = Dispatcher(
        journal=world,
        verify=world.verify,
        prepare=world.prepare,
        entry_doubts=world.entry_doubts,
        stop_move_unknown=world.stop_move_unknown,
        stop_state=world.stop_state,
        clock=world.clock,
        modifications=no_previous_modification(),
        **over,
    )
    dispatcher.dispatch(world.command)
    return next(
        reason for (_, after), reason in zip(world.moves, world.reasons, strict=True) if after is CommandStatus.SENDING
    )


def test_the_move_to_sending_says_which_key_verified_the_signature() -> None:
    world = World(entry())
    reason = sent(world, sending_note=lambda command: f"signature vérifiée, clé {command.key_id}")
    assert reason == f"appel au terminal ; signature vérifiée, clé {world.command.key_id}"


def test_without_the_note_the_written_reason_is_unchanged() -> None:
    assert sent(World(entry())) == "appel au terminal"


def test_a_refused_signature_is_never_noted_as_verified() -> None:
    world = World(entry())
    world.refusals = ("SIGNATURE_INVALID",)
    with pytest.raises(StopIteration):
        sent(world, sending_note=lambda command: f"signature vérifiée, clé {command.key_id}")
    assert all("vérifiée" not in reason for reason in world.reasons)


# --- audit d'une ouverture --------------------------------------------------------------------------------------------

AT = NOW + timedelta(seconds=1)


class Store:
    """Magasin des contrats en mémoire : l'intention est enregistrée, rien ne l'a encore consommée."""

    def __init__(self, recorded: TradeIntent) -> None:
        self.recorded = recorded
        self.written: list[str] = []

    def get(self, kind: type[Any], **_: Any) -> Any:
        return self.recorded if kind is TradeIntent else None

    def command_using(self, **_: Any) -> None:
        return None

    def put(self, item: Any, *, connection: Any) -> None:
        del connection
        self.written.append(type(item).__name__)


class Transactions:
    @contextmanager
    def begin(self) -> Iterator[object]:
        yield object()


class BrokenAudit:
    def __init__(self) -> None:
        self.attempts = 0

    def record(self, *_: Any, **__: Any) -> NoReturn:
        self.attempts += 1
        raise OSError("texte-interne-d-une-erreur")


def issue(monkeypatch: pytest.MonkeyPatch, the_intent: TradeIntent, audit: Any) -> tuple[Store, Callable[[], Any]]:
    store = Store(the_intent)
    monkeypatch.setattr(issuance, "ContractStore", lambda engine: store)
    issuer = CommandIssuer(cast(Engine, Transactions()), audit=audit, keyring=RING, binding=BINDING, settings=SETTINGS)
    ids = the_intent.intent_id
    return store, lambda: issuer.issue(intent=the_intent, risk=risk(ids), compliance=compliance(ids), now=AT)


def test_an_opening_whose_audit_failed_is_never_handed_over(monkeypatch: pytest.MonkeyPatch) -> None:
    audit = BrokenAudit()
    store, run = issue(monkeypatch, intent(), audit)
    with capture_logs() as logs, pytest.raises(OpeningNotAuditedError) as caught:
        run()
    assert store.written == ["RiskDecision", "ComplianceDecision", "OrderCommand"]  # écrite, donc jamais resignée
    assert audit.attempts == 1  # aucune nouvelle tentative
    assert not isinstance(caught.value, CommandRefusedError)  # ce n'est pas un refus : la commande existe
    told = [log for log in logs if log["event"] == "order_command_issue_audit_failed"]
    assert [log["log_level"] for log in told] == ["critical"]
    assert "texte-interne" not in repr(logs) + str(caught.value)


def test_an_audited_opening_is_handed_over_with_its_event(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    log = AuditLog(tmp_path / "audit.jsonl", FixedClock(NOW), actor="control")
    _, run = issue(monkeypatch, intent(), log)
    command = run()
    [event] = log.events()
    assert (event.category, event.action) == ("ORDER", "order_command.issued")
    assert event.payload["command_id"] == str(command.command_id)
    assert event.payload["account_ref"] == command.account_ref
    assert command.signature not in event.payload.values()
