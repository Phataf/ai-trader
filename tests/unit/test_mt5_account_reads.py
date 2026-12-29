"""Lecture du compte par le service XM (ADR 0058, § 5) : onze lectures brutes, et aucune fonction d'envoi à portée.

- Le lecteur ne garde que des fonctions de lecture, toutes prises sur un seul courtier.
- Toute erreur remonte telle quelle : le lecteur ne traduit, ne complète et ne devine rien.
- Une lecture ne vaut que si la session et le compte n'ont pas changé. Un autre compte, vu une seule fois, arrête toute
  lecture pour toujours.
"""

from __future__ import annotations

import ast
import inspect
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tests.fake_broker_support import START
from tests.mt5_support import demo_config
from tests.simulation_support import SESSION, session_account
from traderia.core.contracts import DataOrigin
from traderia.core.ports import (
    BrokerDisconnectedError,
    BrokerOrderType,
    BrokerSymbolError,
    FixedClock,
    SecretValue,
)
from traderia.mt5 import account_reads
from traderia.mt5.account_reads import AccountChangedError, AccountReads
from traderia.mt5.errors import AttestationError, Mt5Error, NotVerifiedError
from traderia.mt5.fake_broker import FakeAccount, FakeBroker

pytestmark = pytest.mark.unit

ACCOUNT = session_account()
FAKE = FakeAccount(login=ACCOUNT.login, server=ACCOUNT.server, balance=Decimal(100))
READS: dict[str, tuple[tuple[Any, ...], dict[str, Any]]] = {
    "terminal_info": ((), {}),
    "account_info": ((), {}),
    "positions": ((), {"symbol": "EURUSD#", "magic": 7, "comment": "TIA"}),
    "open_orders": ((), {"symbol": "EURUSD#", "magic": 7, "comment": "TIA"}),
    "history_orders": ((1, 2), {"magic": 7, "comment": "TIA"}),
    "history_deals": ((1, 2), {"magic": 7, "comment": "TIA", "position_ticket": 9}),
    "symbol_info": (("EURUSD#",), {}),
    "last_tick": (("EURUSD#",), {}),
    "calc_margin": ((BrokerOrderType.SELL, "EURUSD#", Decimal(1), Decimal("1.1")), {}),
}
"""Les neuf lectures du courtier, avec tous leurs paramètres. S'y ajoutent ``session_epoch`` et ``attest``."""


class Session:
    """Numéro de session, tenu par celui qui ouvre la connexion."""

    def __init__(self) -> None:
        self.epoch = 1

    def __call__(self) -> int:
        return self.epoch


class Recording:
    """Courtier qui note chaque lecture et rend un objet marqué, ou lève ce qu'on lui demande."""

    data_origin = DataOrigin.SIMULATED

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.error: Exception | None = None
        self.answer = object()

    def _read(self, name: str, *args: Any, **kwargs: Any) -> Any:
        self.calls.append((name, args, kwargs))
        if self.error is not None:
            raise self.error
        return self.answer


def _recorded(name: str) -> Callable[..., Any]:
    def read(self: Recording, *args: Any, **kwargs: Any) -> Any:
        return self._read(name, *args, **kwargs)

    return read


for _name in READS:
    setattr(Recording, _name, _recorded(_name))


def connected(account: FakeAccount = FAKE) -> FakeBroker:
    broker = FakeBroker(clock=FixedClock(START), account=account, symbols=())
    broker.connect(account.login, account.server, SecretValue("x"))
    return broker


def reads(broker: Any, session: Callable[[], int] | None = None) -> AccountReads:
    return AccountReads(broker, account=ACCOUNT, session_epoch=session or Session())


# --- aucune fonction d'envoi à portée ---------------------------------------------------------------------------------


def test_the_reader_offers_eleven_reads_and_nothing_that_writes() -> None:
    public = {name for name, _ in inspect.getmembers(AccountReads) if not name.startswith("_")}
    assert public == {*READS, "session_epoch", "attest", "data_origin", "account_ref", "account_changed", "comes_from"}


def test_the_reader_does_not_keep_the_broker() -> None:
    broker = connected()
    mine = reads(broker)
    assert not hasattr(mine, "__dict__")
    kept = [getattr(mine, name) for name in AccountReads.__slots__]
    assert all(value is not broker for value in kept)
    bound = {value.__func__.__name__ for value in kept if getattr(value, "__self__", None) is broker}
    assert bound == set(READS)


def test_no_word_of_the_module_connects_checks_or_sends() -> None:
    """Lu dans l'arbre du code : ni attribut, ni nom, ni chaîne exacte."""
    tree = ast.parse(Path(inspect.getfile(account_reads)).read_text(encoding="utf-8"))
    words = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    words |= {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    words |= {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.alias)}
    words |= {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    assert not words & {"connect", "disconnect", "check", "send", "order_send", "order_check", "BrokerPort", "getattr"}


# --- chaque lecture est transmise telle quelle ------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(READS))
def test_each_read_passes_every_argument_and_returns_the_answer_untouched(name: str) -> None:
    broker = Recording()
    args, kwargs = READS[name]
    assert getattr(reads(broker), name)(*args, **kwargs) is broker.answer
    assert broker.calls == [(name, args, kwargs)]


@pytest.mark.parametrize("name", sorted(READS))
@pytest.mark.parametrize(
    "error",
    [BrokerDisconnectedError("perdue"), BrokerSymbolError("inconnu"), Mt5Error("lecture", -10004), KeyError("x")],
    ids=lambda error: type(error).__name__,
)
def test_every_error_goes_up_unchanged(name: str, error: Exception) -> None:
    broker = Recording()
    broker.error = error
    args, kwargs = READS[name]
    with pytest.raises(type(error)) as raised:
        getattr(reads(broker), name)(*args, **kwargs)
    assert raised.value is error


def test_the_origin_is_the_one_the_broker_declares() -> None:
    assert reads(connected()).data_origin is DataOrigin.SIMULATED
    assert reads(connected()).account_ref == SESSION


# --- la même session et le même compte --------------------------------------------------------------------------------


def test_a_reading_made_in_one_session_on_the_declared_account_is_attested() -> None:
    session = Session()
    mine = reads(connected(), session)
    session.epoch = 4
    proof = mine.attest(mine.session_epoch)
    assert (proof.account_ref, proof.session_epoch) == (SESSION, 4)


@pytest.mark.parametrize(("begun", "now"), [(1, 2), (2, 1), (0, 0), (1, 0)])
def test_a_session_lost_or_renewed_is_not_attested(begun: int, now: int) -> None:
    session = Session()
    broker = Recording()
    mine = reads(broker, session)
    session.epoch = now
    with pytest.raises(AttestationError) as refused:
        mine.attest(begun)
    assert not isinstance(refused.value, AccountChangedError)
    assert broker.calls == []  # rien n'est relu : la lecture ne vaut déjà plus


def test_a_session_renewed_while_the_account_is_read_again_is_not_attested() -> None:
    session = Session()
    broker = connected()
    whole = broker.account_info

    class Renewing(FakeBroker):
        def account_info(self) -> Any:
            session.epoch += 1
            return whole()

    with pytest.raises(AttestationError):
        reads(Renewing(clock=FixedClock(START), account=FAKE, symbols=()), session).attest(1)


@pytest.mark.parametrize(
    "change", [{"login": 99}, {"server": "autre-serveur"}, {"trade_mode_raw": 2}, {"trade_mode_raw": 1}]
)
def test_another_account_stops_every_read_for_good(change: dict[str, Any]) -> None:
    """Un compte réel, un concours ou un autre numéro : plus rien ne se lit, sorties comprises, elles pourraient toucher
    le mauvais compte. Le connecteur réel ferme sa session au même constat."""
    session = Session()
    broker = connected(replace(FAKE, **change))
    mine = reads(broker, session)
    with pytest.raises(AccountChangedError) as refused:
        mine.attest(1)
    assert all(str(value) not in str(refused.value) for value in change.values())  # jamais la valeur lue
    for name, (args, kwargs) in READS.items():
        with pytest.raises(NotVerifiedError):
            getattr(mine, name)(*args, **kwargs)
    with pytest.raises(NotVerifiedError):
        mine.attest(1)


def test_a_new_session_on_the_declared_account_does_not_forget_it() -> None:
    """Le terminal se perd, puis montre de nouveau le compte déclaré : ce lecteur ne lit plus jamais."""
    session = Session()
    broker = connected(replace(FAKE, login=77))
    mine = reads(broker, session)
    assert not mine.account_changed
    with pytest.raises(AccountChangedError):
        mine.attest(1)
    broker._account = FAKE
    session.epoch = 2
    assert mine.account_changed
    for ask in (mine.positions, lambda: mine.attest(2)):
        with pytest.raises(NotVerifiedError):
            ask()


def test_an_unreadable_account_attests_nothing_and_blames_nobody() -> None:
    broker = connected()
    mine = reads(broker)
    broker.lose_terminal()
    with pytest.raises(BrokerDisconnectedError):
        mine.attest(1)
    broker.connect(FAKE.login, FAKE.server, SecretValue("x"))
    assert mine.attest(1).account_ref == SESSION  # une lecture manquée n'est pas un autre compte


@pytest.mark.parametrize("other", [demo_config(), None, SESSION])
def test_only_a_session_account_can_be_read(other: Any) -> None:
    with pytest.raises(TypeError):
        AccountReads(connected(), account=other, session_epoch=Session())


# --- d'où viennent les lectures ---------------------------------------------------------------------------------------


def test_the_reader_says_exactly_which_broker_it_reads() -> None:
    broker = connected()
    mine = reads(broker)
    assert mine.comes_from(broker)
    assert not mine.comes_from(connected())
    assert not mine.comes_from(None)


@pytest.mark.parametrize("name", sorted(READS))
def test_one_read_taken_elsewhere_is_enough_to_refuse(name: str) -> None:
    """Un seul remplacement, posé sur l'objet avant la construction, ne passe pas pour une lecture de ce courtier."""
    broker, other = connected(), connected()
    setattr(broker, name, getattr(other, name))
    assert not reads(broker).comes_from(broker)
