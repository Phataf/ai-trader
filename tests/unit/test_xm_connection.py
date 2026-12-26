"""La connexion du service XM en développement (ADR 0058, § 3, 5 et 7) : le courtier factice, et lui seul.

- Chaque connexion vérifiée a son numéro ; une session perdue ne reprend jamais le sien.
- Le rythme des tentatives est celui du connecteur, sans copie : attente croissante, pause et alerte.
- Un autre compte arrête tout, vu à la connexion ou en cours de session.
- Rien de cela ne charge l'adaptateur réel.
"""

from __future__ import annotations

import inspect
import random
import subprocess
import sys
from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest

from tests.fake_broker_support import START
from tests.mt5_support import FakeTime
from tests.simulation_support import SESSION, session_account
from traderia.control.xm_development import XmDevelopmentError, XmDevelopmentScope
from traderia.core.contracts import DataOrigin
from traderia.core.contracts.compliance import ReconnectPolicy
from traderia.core.ports import BrokerDisconnectedError, FixedClock
from traderia.mt5.account_reads import AccountChangedError
from traderia.mt5.errors import AccountVerificationError, AttestationError, NotVerifiedError
from traderia.mt5.fake_broker import FakeAccount, FakeBroker
from traderia.mt5.session import ReconnectPendingError, SessionEvent, SessionEventKind, SessionState
from traderia.runtime.xm_connection import DevelopmentSession, XmConnection
from traderia.runtime.xm_scope import XmGround

pytestmark = pytest.mark.unit

ACCOUNT = session_account()
FAKE = FakeAccount(login=ACCOUNT.login, server=ACCOUNT.server, balance=Decimal(100))
POLICY = ReconnectPolicy()
REAL = 2  # ACCOUNT_TRADE_MODE_REAL


class NoJitter(random.Random):
    """Attentes exactes : 1, 2, 4 secondes."""

    def uniform(self, a: float, b: float) -> float:
        return 0.0


class Bench:
    def __init__(self, account: FakeAccount = FAKE) -> None:
        self.time = FakeTime()
        self.events: list[SessionEvent] = []
        self.broker = FakeBroker(clock=FixedClock(START), account=account, symbols=())
        self.connects = 0
        self.session = DevelopmentSession(self.broker, account=ACCOUNT)
        self.reads = self.session.reads
        self.connection = self.connect_with(self.session)

    def connect_with(self, session: DevelopmentSession) -> XmConnection:
        return XmConnection(
            ground(self.broker, self.session),
            session,
            policy=POLICY,
            monotonic=self.time.monotonic,
            sleep=self.time.sleep,
            rng=NoJitter(),
            on_event=self.events.append,
        )

    def shows(self, **change: Any) -> None:
        """Quelqu'un change de compte dans le terminal ; la session du terminal reste ouverte."""
        self.broker._account = replace(self.broker._account, **change)

    @property
    def kinds(self) -> list[SessionEventKind]:
        return [event.kind for event in self.events]


def ground(broker: FakeBroker, session: DevelopmentSession) -> XmGround:
    scope = XmDevelopmentScope(
        broker_origin=DataOrigin.SIMULATED, same_broker=True, account=ACCOUNT, database_refusals=()
    )
    return XmGround(scope=scope, broker=broker, reads=session.reads)


@pytest.fixture
def bench() -> Bench:
    return Bench()


# --- numéro de la session ---------------------------------------------------------------------------------------------


def test_nothing_is_attested_before_the_first_verified_connection(bench: Bench) -> None:
    assert bench.session.session_epoch == 0 and not bench.session.session_open
    with pytest.raises(AttestationError):
        bench.reads.attest(0)


def test_the_first_proof_opens_the_session_and_reads_the_account(bench: Bench) -> None:
    bench.connection.prove()
    assert bench.session.session_epoch == 1 and bench.session.verified
    assert bench.reads.attest(1).account_ref == SESSION
    bench.connection.prove()
    assert bench.session.session_epoch == 1 and bench.kinds == [SessionEventKind.CONNECTED]


def test_a_lost_terminal_is_found_again_under_another_number(bench: Bench) -> None:
    bench.connection.prove()
    bench.broker.lose_terminal()
    with pytest.raises(BrokerDisconnectedError):
        bench.reads.positions()
    bench.connection.prove()  # un seul appel suffit : la perte se constate avant la tentative
    assert bench.session.session_epoch == 2
    assert bench.kinds == [SessionEventKind.CONNECTED, SessionEventKind.RECONNECTED]
    with pytest.raises(AttestationError):
        bench.reads.attest(1)  # une lecture commencée avant la perte ne prouve rien


def test_a_closed_session_has_no_number(bench: Bench) -> None:
    bench.connection.prove()
    bench.connection.close()
    assert bench.session.session_epoch == 0 and not bench.session.session_open
    with pytest.raises(BrokerDisconnectedError):
        bench.reads.positions()
    bench.connection.close()  # deux fois ne change rien
    bench.connection.prove()
    assert bench.session.session_epoch == 2


# --- rythme des tentatives --------------------------------------------------------------------------------------------


def test_a_refused_connection_waits_before_the_next_try(bench: Bench) -> None:
    bench.broker.refuse_connections()
    for _ in range(3):
        with pytest.raises(ReconnectPendingError) as pending:
            bench.connection.prove()
        assert pending.value.state is SessionState.WAITING
    assert bench.kinds == [SessionEventKind.ATTEMPT_FAILED]  # une seule tentative pour trois passages
    assert bench.time.sleeps == []  # un passage ne dort jamais
    bench.broker.refuse_connections(False)
    bench.time.now += 2
    bench.connection.prove()
    assert bench.session.session_epoch == 1


def test_too_many_tries_pause_with_one_alert(bench: Bench) -> None:
    bench.broker.refuse_connections()
    for _ in range(POLICY.max_in_10_minutes + 3):
        with pytest.raises(ReconnectPendingError) as pending:
            bench.connection.prove()
        bench.time.now += 25
    assert pending.value.state is SessionState.PAUSED
    assert bench.kinds == [*[SessionEventKind.ATTEMPT_FAILED] * POLICY.max_in_10_minutes, SessionEventKind.PAUSED]
    assert bench.events[-1].alert


def test_opening_waits_no_longer_than_allowed(bench: Bench) -> None:
    bench.broker.refuse_connections()
    with pytest.raises(ReconnectPendingError):
        bench.connection.open(max_wait_seconds=1.5)
    assert sum(bench.time.sleeps) <= 1.5
    bench.broker.refuse_connections(False)
    bench.connection.open(max_wait_seconds=30)
    assert bench.session.session_epoch == 1


# --- un autre compte --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"trade_mode_raw": REAL}, "ACCOUNT_REAL_REFUSED"),
        ({"currency": "EUR"}, "ACCOUNT_CURRENCY_MISMATCH"),
        ({"leverage": 500}, "ACCOUNT_LEVERAGE_MISMATCH"),
    ],
)
@pytest.mark.parametrize("opening", [True, False])
def test_an_account_that_differs_is_refused_and_never_tried_again(
    change: dict[str, Any], reason: str, opening: bool
) -> None:
    bench = Bench(replace(FAKE, **change))

    def ask() -> None:
        bench.connection.open(max_wait_seconds=60) if opening else bench.connection.prove()

    for _ in range(3):
        with pytest.raises(AccountVerificationError) as refused:
            ask()
        assert refused.value.reasons == (reason,)
        bench.time.now += 700
    assert bench.kinds == [SessionEventKind.STOPPED] and bench.events[0].alert  # une seule tentative
    assert bench.session.session_epoch == 0
    with pytest.raises(BrokerDisconnectedError):
        bench.reads.positions()


@pytest.mark.parametrize("change", [{"login": 77}, {"server": "Autre-Demo"}, {"trade_mode_raw": REAL}])
@pytest.mark.parametrize("seen_first_by_a_read", [True, False])
def test_an_account_that_changes_stops_everything(
    bench: Bench, change: dict[str, Any], seen_first_by_a_read: bool
) -> None:
    """Le changement se voit d'abord à la fin d'une lecture, ou à la preuve du passage suivant : même refus."""
    bench.connection.prove()
    bench.shows(**change)
    if seen_first_by_a_read:
        with pytest.raises(AccountChangedError):
            bench.reads.attest(1)
        with pytest.raises(NotVerifiedError):
            bench.reads.positions()
    with pytest.raises(AccountVerificationError) as refused:
        bench.connection.prove()
    assert refused.value.reasons == ("ACCOUNT_CHANGED",)
    assert bench.session.session_epoch == 0
    with pytest.raises(NotVerifiedError):
        bench.reads.positions()


@pytest.mark.parametrize("lost_after", [True, False])
@pytest.mark.parametrize("opening", [True, False])
def test_another_account_seen_once_by_a_read_is_never_forgotten(bench: Bench, lost_after: bool, opening: bool) -> None:
    """Une lecture voit un autre compte, puis le terminal se perd et montre de nouveau le compte déclaré : le service ne
    se reconnecte pas."""
    bench.connection.prove()
    bench.shows(login=77)
    with pytest.raises(AccountChangedError):
        bench.reads.attest(1)
    bench.shows(login=ACCOUNT.login)
    if lost_after:
        bench.broker.lose_terminal()
    for _ in range(2):
        with pytest.raises(AccountVerificationError) as refused:
            bench.connection.open(max_wait_seconds=60) if opening else bench.connection.prove()
        assert refused.value.reasons == ("ACCOUNT_CHANGED",)
        bench.time.now += 700
    assert bench.kinds == [SessionEventKind.CONNECTED] and bench.session.session_epoch == 0


def test_the_declared_account_shown_again_does_not_reopen_the_service(bench: Bench) -> None:
    """Un autre compte a été vu : seul un nouveau service repart."""
    bench.connection.prove()
    bench.shows(login=77)
    with pytest.raises(AccountVerificationError):
        bench.connection.prove()
    bench.shows(login=ACCOUNT.login)
    bench.time.now += 700
    for ask in (bench.connection.prove, lambda: bench.connection.open(max_wait_seconds=60)):
        with pytest.raises(AccountVerificationError):
            ask()
    assert bench.kinds == [SessionEventKind.CONNECTED]


def test_an_unreadable_account_is_not_another_account(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    bench.connection.prove()

    def lost() -> Any:
        raise BrokerDisconnectedError("terminal perdu")

    monkeypatch.setattr(bench.broker, "account_info", lost)
    bench.broker.lose_terminal()
    with pytest.raises(ReconnectPendingError):
        bench.connection.prove()
    monkeypatch.undo()
    bench.time.now += 2
    bench.connection.prove()
    assert bench.session.session_epoch == 2


# --- ce que la pièce peut faire ---------------------------------------------------------------------------------------


def test_only_the_fake_broker_opens() -> None:
    class Derived(FakeBroker):
        pass

    for other in (Derived(clock=FixedClock(START), account=FAKE, symbols=()), object()):
        with pytest.raises(XmDevelopmentError):
            DevelopmentSession(other, account=ACCOUNT)  # type: ignore[arg-type]


def test_the_connection_belongs_to_the_broker_that_was_verified(bench: Bench) -> None:
    with pytest.raises(XmDevelopmentError):
        bench.connect_with(DevelopmentSession(Bench().broker, account=ACCOUNT))
    with pytest.raises(XmDevelopmentError):
        bench.connect_with(DevelopmentSession(bench.broker, account=ACCOUNT))  # même courtier, autres numéros


def test_the_connection_offers_no_read_and_no_sending() -> None:
    public = {name for name, _ in inspect.getmembers(XmConnection) if not name.startswith("_")}
    assert public == {"open", "prove", "close"}


def test_a_fresh_interpreter_loads_no_real_adapter() -> None:
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys\n"
            "import traderia.runtime.xm_connection, traderia.runtime.xm_scope, traderia.mt5.prepare\n"
            "print(sorted(set(sys.modules) & {'MetaTrader5', 'traderia.mt5.adapter', 'traderia.mt5.official'}))\n",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert (done.returncode, done.stdout.strip()) == (0, "[]"), done.stderr[-500:]
