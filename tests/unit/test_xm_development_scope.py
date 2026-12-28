"""Le service XM en développement ne démarre qu'avec le faux courtier et une base d'essai (ADR 0058, § 3).

Les barrières 1 à 3 se vérifient en une fois, avant toute lecture du compte. Un essai par refus, et un par lecture
impossible. Le refus nomme ce qui diffère, jamais la valeur lue.
"""

from __future__ import annotations

import ast
from dataclasses import fields, replace
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy import Engine

from tests.fake_broker_support import START
from tests.mt5_support import demo_config
from tests.simulation_support import SESSION, session_account
from tests.simulation_support import scope as simulation
from traderia.control.simulation import SimulationScopeError, ephemeral_keyring, require_scope
from traderia.control.xm_development import XmDevelopmentError, XmDevelopmentScope, require_development
from traderia.core.contracts import DataOrigin
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.mt5.account_reads import AccountReads
from traderia.mt5.fake_broker import FakeAccount, FakeBroker
from traderia.runtime.xm_scope import XmGround, open_development, read_database
from traderia.storage.db.disposable import DisposableFacts, disposable_refusals

pytestmark = pytest.mark.unit

ACCOUNT = session_account()
NAME = "traderia_test_0123456789"
CONTROL, EXECUTION = "tia_control", "tia_exec"
FACTS = {
    role: DisposableFacts(database=NAME, role=role, kind=EnvironmentKind.SIMULATION) for role in (CONTROL, EXECUTION)
}


PLACE = {CONTROL: "control", EXECUTION: "execution"}
SRC = Path(__file__).resolve().parents[2] / "src" / "traderia"


def broker(kind: type[FakeBroker] = FakeBroker) -> FakeBroker:
    account = FakeAccount(login=ACCOUNT.login, server=ACCOUNT.server, balance=Decimal(100))
    return kind(clock=FixedClock(START), account=account, symbols=())


def reads_of(source: Any, account_ref: str = SESSION) -> AccountReads:
    return AccountReads(source, account=session_account(account_ref), session_epoch=lambda: 1)


class Derived(FakeBroker):
    """Une classe dérivée pourrait envoyer ailleurs."""


class Claiming:
    """Se dit simulé, sans être le faux courtier."""

    data_origin = DataOrigin.SIMULATED


class Containing:
    """Dit contenir le faux courtier : rien ne prouve qu'il lit chez lui."""

    def __init__(self, inside: FakeBroker) -> None:
        self.broker = self._broker = inside


def opened(**over: Any) -> XmGround:
    same = broker()
    values: dict[str, Any] = {
        "orders": same,
        "reads": reads_of(same),
        "control": FACTS[CONTROL],
        "execution": FACTS[EXECUTION],
        "account": ACCOUNT,
    }
    values.update(over)
    return open_development(**values)


def test_the_fake_broker_and_a_test_database_open_the_scope() -> None:
    same = broker()
    mine = reads_of(same)
    ground = opened(orders=same, reads=mine)
    assert ground.scope.account_ref == SESSION
    assert ground.broker is same and ground.reads is mine
    assert require_development(ground.scope) is ground.scope


# --- barrière 1 : le faux courtier, par son type exact ----------------------------------------------------------------


@pytest.mark.parametrize("other", [broker(Derived), Claiming(), Containing(broker()), FakeBroker, None])
def test_any_other_gateway_refuses_the_start(other: Any) -> None:
    with pytest.raises(XmDevelopmentError, match="courtier"):
        opened(orders=other, reads=other)


# --- barrière 2 : lectures et envois viennent du même objet -----------------------------------------------------------


class DerivedReads(AccountReads):
    """Une classe dérivée pourrait lire ailleurs."""


@pytest.mark.parametrize("reads", [reads_of(broker()), reads_of(broker(Derived)), broker(), Claiming(), None])
def test_reading_elsewhere_than_where_orders_go_refuses_the_start(reads: Any) -> None:
    with pytest.raises(XmDevelopmentError, match="même objet"):
        opened(reads=reads)


def test_only_the_known_reader_is_believed_when_it_says_what_it_reads() -> None:
    """Le courtier lui-même est refusé aussi : le service lirait avec un objet qui sait envoyer."""
    same = broker()
    derived = DerivedReads(same, account=ACCOUNT, session_epoch=lambda: 1)
    for other in (Containing(same), derived, same):
        with pytest.raises(XmDevelopmentError, match="même objet"):
            opened(orders=same, reads=other)


def test_reading_for_another_account_refuses_the_start() -> None:
    same = broker()
    with pytest.raises(XmDevelopmentError, match="même compte"):
        opened(orders=same, reads=reads_of(same, "sim-s02"))


# --- barrière 3 : une base d'essai, dite par elle-même ----------------------------------------------------------------


@pytest.mark.parametrize("role", [CONTROL, EXECUTION])
@pytest.mark.parametrize(
    ("change", "named"),
    [
        ({"database": "traderia_dev"}, "nom"),  # la base du propriétaire
        ({"database": "traderia_sim"}, "nom"),  # DEV-SIM
        ({"database": "copie_traderia_test_01"}, "nom"),
        ({"database": "traderia_test"}, "nom"),
        ({"database": "traderia_test_"}, "nom"),
        ({"database": "Traderia_Test_01"}, "nom"),
        ({"database": NAME + "\n"}, "nom"),
        ({"database": ""}, "nom"),
        ({"kind": EnvironmentKind.OPERATIONAL}, "SIMULATION"),
        ({"kind": None}, "SIMULATION"),
        ({"role": "tia_ops"}, "rôle"),
    ],
)
def test_each_fact_read_in_the_database_can_refuse(role: str, change: dict[str, Any], named: str) -> None:
    with pytest.raises(XmDevelopmentError, match=named) as refused:
        opened(**{PLACE[role]: replace(FACTS[role], **change)})
    value = next(iter(change.values()))
    if isinstance(value, str) and value.strip():
        assert value.strip() not in str(refused.value)  # jamais la valeur lue


def test_the_two_connections_must_reach_the_same_database() -> None:
    facts = {**FACTS, EXECUTION: replace(FACTS[EXECUTION], database=NAME + "_autre")}
    assert disposable_refusals(facts) == ("les deux connexions n'ouvrent pas la même base",)
    with pytest.raises(XmDevelopmentError, match="même base"):
        opened(execution=facts[EXECUTION])


def test_the_same_connection_twice_is_refused() -> None:
    """Deux connexions, une par rôle : la même donnée deux fois n'a qu'un des deux rôles."""
    with pytest.raises(XmDevelopmentError, match="rôle"):
        opened(execution=FACTS[CONTROL])


def test_no_database_at_all_is_a_refusal() -> None:
    assert disposable_refusals({}) == ("aucune base lue",)


@pytest.mark.parametrize("error", [OSError("adresse interne"), ValueError("adresse interne"), KeyError("adresse")])
def test_an_unreadable_database_gives_no_fact(error: Exception) -> None:
    def failing(engine: Engine) -> DisposableFacts:
        raise error

    assert read_database(cast(Engine, object()), read=failing) is None
    assert read_database(cast(Engine, object()), read=lambda engine: FACTS[CONTROL]) is FACTS[CONTROL]


@pytest.mark.parametrize("place", ["control", "execution"])
def test_a_missing_fact_refuses_the_start(place: str) -> None:
    with pytest.raises(XmDevelopmentError, match="illisible"):
        opened(**{place: None})


# --- deux connexions, jamais dans les mêmes mains ---------------------------------------------------------------------


def _connections(annotation: ast.AST) -> int:
    """Connexions qu'une annotation peut tenir, nom court ou entier. Une collection en tient plusieurs. Une fonction
    qui en prend une n'en tient aucune ; une fonction qui en rend une la donne."""
    if isinstance(annotation, ast.Name | ast.Attribute):
        return int(ast.unparse(annotation).rpartition(".")[2] in {"Engine", "Connection"})
    if isinstance(annotation, ast.Subscript):
        if ast.unparse(annotation.value).rpartition(".")[2] != "Callable":
            return 2 * _connections(annotation.slice)
        return _connections(annotation.slice.elts[-1]) if isinstance(annotation.slice, ast.Tuple) else 0
    return sum(_connections(part) for part in ast.iter_child_nodes(annotation))


def holding_both(source: str) -> list[str]:
    """Fonctions qui reçoivent deux connexions, et classes qui en gardent deux."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            args = node.args
            given = [one.annotation for one in (*args.posonlyargs, *args.args, *args.kwonlyargs)]
        elif isinstance(node, ast.ClassDef):
            given = [one.annotation for one in node.body if isinstance(one, ast.AnnAssign)]
        else:
            continue
        if sum(_connections(one) for one in given if one is not None) > 1:
            found.append(node.name)
    return found


def test_no_function_of_the_service_receives_both_connections() -> None:
    """ADR 0058, § 2 : contrôle et exécution gardent chacun leur connexion. Le nom des fichiers suit les pièces du
    service : une pièce neuve est lue sans rien ajouter ici."""
    files = [*(SRC / "runtime").glob("xm_*.py"), *(SRC / "control_service").glob("xm_*.py")]
    assert files
    assert {path.name: holding_both(path.read_text(encoding="utf-8")) for path in files} == {p.name: [] for p in files}
    assert not {"control", "execution"} & {field.name for field in fields(XmGround)}


@pytest.mark.parametrize(
    ("source", "seen"),
    [
        ("def f(a: Engine, b: Engine): ...\n", ["f"]),
        ("def f(a: Engine, *, b: Connection | None): ...\n", ["f"]),
        ("def f(both: tuple[Engine, Engine]): ...\n", ["f"]),
        ("def f(both: dict[str, Engine]): ...\n", ["f"]),
        ("async def f(a: Engine | None, b: Engine): ...\n", ["f"]),
        ("def f(a: sqlalchemy.Engine, b: sqlalchemy.engine.Connection): ...\n", ["f"]),
        ("def f(a: Engine, opens: Callable[[], Engine]): ...\n", ["f"]),
        ("class Held:\n    a: Engine\n    b: Engine\n", ["Held"]),
        ("def f(a: Engine, b: str): ...\n", []),
        ("def f(a: Engine, read: Callable[[Engine], str]): ...\n", []),
        ("class Held:\n    a: Engine\n", []),
    ],
)
def test_the_check_sees_two_connections_together(source: str, seen: list[str]) -> None:
    assert holding_both(source) == seen


# --- le compte --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("other", [demo_config(), None, SESSION])
def test_only_a_session_account_is_accepted(other: Any) -> None:
    """Aucun compte XM, même de démo : le brancher demande un autre texte. Un compte réel n'a pas de configuration."""
    with pytest.raises(XmDevelopmentError, match="compte"):
        opened(account=other)


# --- une seule vérification, tous les refus ensemble ------------------------------------------------------------------


def test_every_refusal_is_named_at_once() -> None:
    facts = {role: replace(FACTS[role], database="traderia_dev", kind=None) for role in FACTS}
    with pytest.raises(XmDevelopmentError) as refused:
        opened(orders=Claiming(), reads=None, account=None, control=facts[CONTROL], execution=facts[EXECUTION])
    text = str(refused.value)
    assert all(word in text for word in ("courtier", "même objet", "compte", "nom", "SIMULATION"))
    assert len(refused.value.refusals) == len(set(refused.value.refusals))


def test_nothing_is_read_from_the_broker_before_the_scope_opens(monkeypatch: pytest.MonkeyPatch) -> None:
    def never(*_: object, **__: object) -> Any:
        raise AssertionError("aucune lecture du compte avant la vérification")

    for name in ("connect", "account_info", "terminal_info", "positions", "open_orders", "check", "send"):
        monkeypatch.setattr(FakeBroker, name, never)
    assert opened().scope.account_ref == SESSION


# --- une portée à part, qui n'ouvre pas les droits de la simulation ---------------------------------------------------


def test_this_scope_opens_neither_the_simulation_status_nor_its_key() -> None:
    mine: Any = opened().scope
    with pytest.raises(SimulationScopeError):
        require_scope(mine)
    with pytest.raises(SimulationScopeError):
        ephemeral_keyring(mine)


@pytest.mark.parametrize("other", [None, object(), simulation(), {"account_ref": SESSION}])
def test_only_this_scope_is_accepted_where_it_is_required(other: Any) -> None:
    with pytest.raises(XmDevelopmentError, match="aucune portée"):
        require_development(other)


@pytest.mark.parametrize(
    "over",
    [
        {"broker_origin": None},
        {"broker_origin": DataOrigin.EXTERNAL_HISTORICAL},
        {"same_broker": False},
        {"same_broker": 1},
        {"account": None},
        {"database_refusals": None},
        {"database_refusals": ("nom",)},
    ],
)
def test_a_scope_built_by_hand_keeps_the_same_refusals(over: dict[str, Any]) -> None:
    facts: dict[str, Any] = {
        "broker_origin": DataOrigin.SIMULATED,
        "same_broker": True,
        "account": ACCOUNT,
        "database_refusals": (),
    }
    assert XmDevelopmentScope(**facts).account_ref == SESSION
    with pytest.raises(XmDevelopmentError):
        XmDevelopmentScope(**{**facts, **over})


@pytest.mark.parametrize(
    "change",
    [
        {"scope": simulation()},
        {"broker": broker(Derived)},
        {"broker": Claiming()},
        {"broker": broker()},
        {"reads": reads_of(broker())},
        {"reads": broker()},
    ],
)
def test_a_ground_built_by_hand_keeps_the_same_refusals(change: dict[str, Any]) -> None:
    with pytest.raises(XmDevelopmentError):
        replace(opened(), **change)
