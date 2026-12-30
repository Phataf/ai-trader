"""Mode observation du compte de démo A (texte n° 2, approuvé avec 2-a) : preuves hors ligne sur le module simulé. Aucun
terminal, aucune connexion. Ce que ces tests ne prouvent pas : que le vrai terminal refuse un ordre quand l'option
« API Python » y est désactivée."""

from __future__ import annotations

import ast
import dataclasses
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tests.fake_broker_support import FX, LOGIN, PASSWORD, SERVER, START, account, make_broker, quote
from tests.mt5_simulator import SimulatedMt5
from tests.mt5_support import FakeTime, demo_config, policy
from traderia.core.contracts.enums import DataOrigin, RequestCategory, Side
from traderia.core.ports import FixedClock
from traderia.mt5 import observation
from traderia.mt5.accounts import DemoAccountConfig
from traderia.mt5.host import HostUnreadableError, LocalMachine, ProcessIdentity
from traderia.mt5.observation import (
    MARKET_FUNCTIONS,
    OBSERVED_ACCOUNT,
    SESSION_FUNCTIONS,
    STATE_FUNCTIONS,
    MarketReads,
    Observation,
    ObservationStoppedError,
)
from traderia.mt5.rate_limit import RateLimiter

pytestmark = pytest.mark.unit

FOLDER = "C:\\TraderIA\\terminals\\xm-demo-a"
EXE = f"{FOLDER}\\terminal64.exe"
WRITES = ("order_send", "order_check", "symbol_select", "login", "market_book_add", "Buy", "Sell", "Close")


class Module(SimulatedMt5):
    """Module simulé qui note tout nom lu et rend les champs du vrai ``terminal_info``."""

    terminal: dict[str, Any]
    gone: frozenset[str]
    account_gone: frozenset[str] = frozenset()
    raising: str = ""  # fonction qui lève une erreur imprévue
    launched: Callable[[], None] | None = None  # ce que fait le poste pendant ``initialize``

    def _enter(self, name: str) -> None:
        if name == self.raising:
            self.calls.append(name)
            _fails()

    def _guard(self, name: str, fn: Any) -> Any:
        self._enter(name)
        return super()._guard(name, fn)

    def shutdown(self) -> None:
        self._enter("shutdown")
        super().shutdown()

    def account_info(self) -> Any:
        raw = super().account_info()
        for name in self.account_gone if raw is not None else ():
            delattr(raw, name)
        return raw

    def terminal_info(self) -> Any:
        raw = super().terminal_info()
        if raw is not None:
            vars(raw).update(self.terminal)
            for name in self.gone:
                delattr(raw, name)
        return raw

    def initialize(self, path: str, **kwargs: Any) -> bool:
        """Rattachement : le terminal garde le compte que le propriétaire y a ouvert."""
        self._enter("initialize")
        self.calls.append("initialize")
        self.initialize_args.append({"path": path, **kwargs})
        if self.launched is not None:
            self.launched()
        if self._refuse_initialize is not None:
            return False
        self.broker.connect(LOGIN, SERVER, PASSWORD)  # tapé par le propriétaire dans le terminal
        return True


class Spy:
    """Ne laisse voir que les noms demandés au module."""

    def __init__(self, module: Module) -> None:
        self.module = module
        self.asked: set[str] = set()

    def __getattr__(self, name: str) -> Any:
        self.asked.add(name)
        return getattr(self.module, name)


@dataclasses.dataclass
class Machine:
    ports: tuple[int, ...] = ()
    terminals: tuple[str, ...] = (EXE, "C:\\Program Files\\MetaTrader 5\\terminal64.exe")
    started: int = 133_000_000_000_000_000  # démarrage du terminal contrôlé, en unités de 100 ns
    log: list[str] | None = None
    held: bool | None = True  # le terminal porte le compte déclaré ; ``None`` : son fichier ne permet pas de le dire

    def open_ports(self) -> tuple[int, ...]:
        return self.ports

    def running_terminals(self) -> tuple[str, ...]:
        return self.terminals

    def terminal_processes(self) -> tuple[ProcessIdentity, ...]:
        if self.log is not None:
            self.log.append("machine")
        return tuple(
            ProcessIdentity(image=image, pid=4000 + 4 * rank, started=self.started)
            for rank, image in enumerate(self.terminals)
        )

    def holds_account(self, terminal_path: str, login: int, server: str) -> bool | None:
        return self.held


def config_a(**over: Any) -> DemoAccountConfig:
    base = {"account_ref": "xm-demo-a", "secret_ref": "xm-demo-a.password", "terminal_path": EXE, "portable": True}
    return demo_config(**(base | over))


class Bench:
    def __init__(self, trade_allowed: bool = True, **over: Any) -> None:
        fake = make_broker(connect=False, account=account(trade_allowed=trade_allowed), algo_trading_enabled=False)
        quote(fake, "1.10000", "1.10010")
        self.module = Module(fake)
        self.module.terminal = {"tradeapi_disabled": True, "dlls_allowed": False, "path": FOLDER, "data_path": FOLDER}
        self.module.gone = frozenset()
        self.machine = Machine()
        self.time = FakeTime()
        self.spy = Spy(self.module)
        self.limiter = RateLimiter(policy(), monotonic=self.time.monotonic, sleep=self.time.sleep)
        self.observation = Observation(
            self.spy, config_a(**over), self.limiter, machine=self.machine, clock=FixedClock(START)
        )


@pytest.fixture
def bench() -> Bench:
    return Bench()


def reasons(call: Callable[[], object]) -> tuple[str, ...]:
    with pytest.raises(ObservationStoppedError) as stopped:
        call()
    assert str(LOGIN) not in str(stopped.value) and "FakeBroker" not in str(stopped.value)
    assert stopped.value.__cause__ is None and stopped.value.__context__ is None  # le message brut ne suit pas
    return stopped.value.reasons


# --- liste fermée de fonctions ------------------------------------------------------------------------------------


def test_the_list_of_functions_is_closed() -> None:
    assert SESSION_FUNCTIONS == ("initialize", "shutdown", "last_error")
    assert STATE_FUNCTIONS == (
        "account_info",
        "terminal_info",
        "positions_get",
        "orders_get",
        "history_orders_get",
        "history_deals_get",
    )
    assert MARKET_FUNCTIONS == ("symbols_get", "symbol_info", "symbol_info_tick")


def test_nothing_else_is_ever_asked_of_the_module(bench: Bench) -> None:
    bench.observation.open()
    bench.observation.batch(lambda market: (market.names(), market.symbol(FX), market.tick(FX)))
    bench.observation.close()
    allowed = {*SESSION_FUNCTIONS, *STATE_FUNCTIONS, *MARKET_FUNCTIONS}
    assert bench.spy.asked <= allowed | {"__name__"} and not bench.spy.asked & set(WRITES)
    assert set(bench.module.calls) <= allowed
    assert not bench.module.sent


def _reachable(root: object) -> list[object]:
    """Tout ce qu'on atteint par attribut, sans ouvrir les fermetures (``__closure__``)."""
    found: list[object] = []
    waiting = [root]
    while waiting:
        item = waiting.pop()
        if any(item is seen for seen in found) or isinstance(item, str | int | float | type):
            continue
        found.append(item)
        names = [*getattr(item, "__dict__", {}), *(s for k in type(item).__mro__ for s in getattr(k, "__slots__", ()))]
        waiting += [getattr(item, n) for n in names if hasattr(item, n)]
        waiting += [getattr(item, "__self__", None)]
        if hasattr(item, "values") and callable(item.values):
            waiting += list(item.values())
    return found


def test_neither_the_module_nor_a_write_is_reachable(bench: Bench) -> None:
    bench.observation.open()
    kept: list[MarketReads] = []
    bench.observation.batch(kept.append)
    for root in (bench.observation, kept[0]):
        for item in _reachable(root):
            if item is bench.limiter or item is bench.machine:
                continue
            assert item is not bench.module and item is not bench.spy
            for name in (*WRITES, "send", "check"):
                assert not callable(getattr(item, name, None)), (type(item), name)


def test_the_official_package_functions_never_leak_their_module() -> None:
    """Une fonction du paquet officiel donne son module par ``__self__``, donc ``order_send``."""
    package = pytest.importorskip("MetaTrader5")
    assert hasattr(package.account_info.__self__, "order_send")  # le danger est réel
    observer = Observation(
        package, config_a(), Bench().limiter, machine=Machine(), clock=FixedClock(START)
    )  # aucune fonction du paquet n'est appelée
    for item in _reachable(observer):
        assert not hasattr(item, "order_send"), type(item)


def test_market_reads_die_with_their_batch(bench: Bench) -> None:
    bench.observation.open()
    kept: list[MarketReads] = []
    bench.observation.batch(kept.append)
    before = len(bench.module.calls)
    with pytest.raises(ObservationStoppedError):
        kept[0].names()
    assert len(bench.module.calls) == before


def _imports_observation(path: Path) -> bool:
    for node in ast.walk(ast.parse(path.read_text("utf-8"))):
        if isinstance(node, ast.ImportFrom):
            if node.module == "traderia.mt5.observation" or (node.level == 1 and node.module == "observation"):
                return True
            if node.module in {"traderia.mt5", None} and any(a.name == "observation" for a in node.names):
                return True
        if isinstance(node, ast.Import) and any(a.name == "traderia.mt5.observation" for a in node.names):
            return True
    return False


def test_the_launcher_is_the_only_code_of_the_project_using_this_mode() -> None:
    """Texte n° 2 approuvé avec 2-a : un point d'entrée, lancé à la main par le propriétaire."""
    root = Path(observation.__file__).resolve().parents[1]
    users = sorted(p.relative_to(root).as_posix() for p in root.rglob("*.py") if _imports_observation(p))
    assert users == [
        "mt5/d12_launch.py",  # D12 : lecture unique, fiche v1.4
        "mt5/histo_launch.py",  # HISTO-XM : lecture unique de l'historique de barres, fiche v2.7.2
        "mt5/observation_launch.py",
        "mt5/r_symbol_launch.py",  # caractéristiques d'exécution de R : lecture unique
    ]
    demo = Path(__file__).resolve().parents[1] / "demo"
    assert not [p.name for p in demo.glob("*.py") if "observation" in p.read_text("utf-8").lower().split('"""')[-1]]


# --- rattachement sans mot de passe --------------------------------------------------------------------------------


def test_it_attaches_without_any_credential(bench: Bench) -> None:
    bench.observation.open()
    assert bench.module.initialize_args == [{"path": EXE, "timeout": 60_000, "portable": True}]


@pytest.mark.parametrize("ref", ["xm-demo-b", "xm-demo-c", "xm-demo-lab", "xm-demo-test"])
def test_only_account_a_is_accepted(ref: str) -> None:
    assert OBSERVED_ACCOUNT == "xm-demo-a"
    path = f"C:\\TraderIA\\terminals\\{ref}\\terminal64.exe"
    assert reasons(lambda: Bench(account_ref=ref, secret_ref=f"{ref}.password", terminal_path=path)) == (
        "ACCOUNT_NOT_OBSERVABLE",
    )


@pytest.mark.parametrize(
    "over",
    [
        {"terminal_path": "C:\\Program Files\\MetaTrader 5\\terminal64.exe"},
        {"terminal_path": "C:\\TraderIA\\terminals\\xm-demo-b\\terminal64.exe"},
        {"portable": False},
    ],
)
def test_a_shared_terminal_is_refused(over: dict[str, Any]) -> None:
    assert reasons(lambda: Bench(**over)) == ("TERMINAL_NOT_DEDICATED",)


def test_a_closed_terminal_is_never_started(bench: Bench) -> None:
    """``initialize`` lancerait le terminal."""
    bench.machine.terminals = ("C:\\Program Files\\MetaTrader 5\\terminal64.exe",)
    assert reasons(bench.observation.open) == ("TERMINAL_NOT_RUNNING",)
    assert bench.module.calls == []


# --- le terminal contrôlé est celui auquel on se rattache (P0-3, V14) ----------------------------------------------


def test_a_terminal_relaunched_by_the_attachment_is_detected_and_left(bench: Bench) -> None:
    """Fermé entre le contrôle et ``initialize`` : MetaTrader relance le même exécutable, au même chemin. Le contrôle de
    chemin passe ; l'instance, elle, a changé. Python se détache ; le terminal lancé reste au propriétaire."""

    def relaunch() -> None:
        bench.machine.started += 1

    bench.module.launched = relaunch
    assert reasons(bench.observation.open) == ("UNEXPECTED_LAUNCH",)
    assert bench.module.calls.count("initialize") == 1 and bench.module.calls[-1] == "shutdown"
    assert not bench.module.sent


def test_a_relaunch_reusing_the_identifier_is_still_detected(bench: Bench) -> None:
    def relaunch() -> None:
        bench.machine.started += 10_000_000  # même PID, une seconde plus tard

    bench.module.launched = relaunch
    assert reasons(bench.observation.open) == ("UNEXPECTED_LAUNCH",)


def test_a_terminal_restarted_between_two_batches_stops_the_next(bench: Bench) -> None:
    bench.observation.open()
    bench.observation.batch(lambda market: market.names())
    bench.machine.started += 1
    calls = len(bench.module.calls)
    assert reasons(lambda: bench.observation.batch(lambda market: market.names())) == ("UNEXPECTED_LAUNCH",)
    assert "symbols_get" not in bench.module.calls[calls:]


def test_a_terminal_restarted_during_a_batch_discards_it(bench: Bench) -> None:
    bench.observation.open()
    assert reasons(lambda: bench.observation.batch(lambda _: setattr(bench.machine, "started", 1))) == (
        "UNEXPECTED_LAUNCH",
    )


def test_two_instances_of_the_dedicated_terminal_prevent_the_attachment(bench: Bench) -> None:
    bench.machine.terminals = (EXE, EXE)
    assert reasons(bench.observation.open) == ("TERMINAL_NOT_UNIQUE",)
    assert bench.module.calls == []


def test_a_terminal_gone_from_the_identities_is_not_running(bench: Bench) -> None:
    bench.machine.terminal_processes = lambda: ()  # type: ignore[method-assign]
    assert reasons(bench.observation.open) == ("TERMINAL_NOT_RUNNING",)
    assert bench.module.calls == []


def test_nothing_waits_between_the_last_check_and_the_attachment(bench: Bench) -> None:
    """La fenêtre entre le contrôle du poste et ``initialize`` ne contient aucune attente du budget de requêtes."""
    bench.machine.log = bench.module.calls
    take = bench.limiter.acquire

    def logged(category: RequestCategory, symbol: str | None = None, *, for_exit: bool = False) -> float:
        bench.module.calls.append("budget")
        return take(category, symbol, for_exit=for_exit)

    bench.limiter.acquire = logged  # type: ignore[method-assign]
    bench.observation.open()
    first = bench.module.calls.index("initialize")
    assert bench.module.calls[first - 1] == "machine"


@pytest.mark.parametrize("port", [22345, 22346])
def test_an_open_port_prevents_the_attachment(bench: Bench, port: int) -> None:
    bench.machine.ports = (port,)
    assert reasons(bench.observation.open) == ("INTERNAL_SERVER_LISTENING",)
    assert bench.module.calls == []


def test_a_refused_attachment_is_not_retried(bench: Bench) -> None:
    bench.module.refuse_initialize(-6)
    assert reasons(bench.observation.open) == ("ATTACH_FAILED",)
    assert reasons(bench.observation.open) == ("ALREADY_STOPPED",)
    assert bench.module.calls.count("initialize") == 1


# --- verrou du terminal : avant et après chaque lot ----------------------------------------------------------------

TERMINAL_FAULTS: list[tuple[str, Any, str]] = [
    ("trade_allowed", True, "TERMINAL_ALGO_TRADING_NOT_OFF"),
    ("trade_allowed", None, "TERMINAL_ALGO_TRADING_NOT_OFF"),
    ("trade_allowed", 0, "TERMINAL_ALGO_TRADING_NOT_OFF"),
    ("tradeapi_disabled", False, "TERMINAL_API_TRADING_NOT_OFF"),
    ("tradeapi_disabled", None, "TERMINAL_API_TRADING_NOT_OFF"),
    ("tradeapi_disabled", 1, "TERMINAL_API_TRADING_NOT_OFF"),
    ("path", "C:\\Program Files\\MetaTrader 5", "TERMINAL_OTHER_INSTANCE"),
    ("path", None, "TERMINAL_OTHER_INSTANCE"),
    ("data_path", "C:\\Users\\Someone\\AppData\\Roaming\\MetaQuotes\\Terminal\\0", "TERMINAL_NOT_PORTABLE"),
    ("data_path", None, "TERMINAL_NOT_PORTABLE"),
    ("connected", False, "TERMINAL_DISCONNECTED"),
]


@pytest.mark.parametrize(("name", "value", "reason"), TERMINAL_FAULTS)
def test_a_terminal_without_its_lock_is_refused(bench: Bench, name: str, value: object, reason: str) -> None:
    bench.module.terminal[name] = value
    assert reason in reasons(bench.observation.open)
    assert bench.module.calls[-1] == "shutdown"
    assert not set(bench.module.calls) & set(MARKET_FUNCTIONS)


@pytest.mark.parametrize(("name", "value", "reason"), TERMINAL_FAULTS)
def test_a_lock_lost_during_a_batch_discards_it(bench: Bench, name: str, value: object, reason: str) -> None:
    bench.observation.open()

    def read(market: MarketReads) -> tuple[str, ...]:
        bench.module.terminal[name] = value
        return market.names()

    assert reason in reasons(lambda: bench.observation.batch(read))
    assert bench.module.calls[-1] == "shutdown"
    assert reasons(lambda: bench.observation.batch(lambda m: m.names())) == ("ALREADY_STOPPED",)


def test_a_lock_lost_between_two_batches_prevents_the_next(bench: Bench) -> None:
    bench.observation.open()
    bench.observation.batch(lambda market: market.names())
    bench.module.terminal["tradeapi_disabled"] = False
    bench.module.calls.clear()
    assert reasons(lambda: bench.observation.batch(lambda m: m.names())) == ("TERMINAL_API_TRADING_NOT_OFF",)
    assert not set(bench.module.calls) & set(MARKET_FUNCTIONS)


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("trade_allowed", "TERMINAL_ALGO_TRADING_NOT_OFF"),
        ("connected", "TERMINAL_DISCONNECTED"),
        ("tradeapi_disabled", "TERMINAL_API_TRADING_NOT_OFF"),
        ("path", "TERMINAL_OTHER_INSTANCE"),
        ("data_path", "TERMINAL_NOT_PORTABLE"),
    ],
)
def test_a_missing_field_is_a_refusal(bench: Bench, name: str, reason: str) -> None:
    bench.module.gone = frozenset({name})
    assert reason in reasons(bench.observation.open)


@pytest.mark.parametrize("function", STATE_FUNCTIONS)
def test_an_unreadable_state_is_never_an_empty_one(bench: Bench, function: str) -> None:
    bench.module.fail_next(function, -10005)
    assert reasons(bench.observation.open) == ("STATE_UNREADABLE",)

    other = Bench()
    other.observation.open()

    def read(market: MarketReads) -> tuple[str, ...]:
        names = market.names()
        other.module.fail_next(function, -10005)
        return names

    assert reasons(lambda: other.observation.batch(read)) == ("STATE_UNREADABLE",)


def test_a_port_opened_or_a_terminal_closed_during_a_batch_stops(bench: Bench) -> None:
    bench.observation.open()
    assert reasons(lambda: bench.observation.batch(lambda _: setattr(bench.machine, "ports", (22346,)))) == (
        "INTERNAL_SERVER_LISTENING",
    )


def test_the_local_machine_is_the_machine_of_the_observation(bench: Bench) -> None:
    machine: observation.Machine = LocalMachine(probe=lambda port: port == 22345, images=lambda: (EXE,))
    watched = Observation(bench.spy, config_a(), bench.limiter, machine=machine, clock=FixedClock(START))
    assert reasons(watched.open) == ("INTERNAL_SERVER_LISTENING",)
    assert "initialize" not in bench.module.calls


def test_an_unreadable_host_stops_the_observation_before_the_attachment(bench: Bench) -> None:
    def unreadable() -> tuple[str, ...]:
        raise HostUnreadableError("illisible")

    machine = LocalMachine(probe=lambda _: False, images=unreadable)
    watched = Observation(bench.spy, config_a(), bench.limiter, machine=machine, clock=FixedClock(START))
    assert reasons(watched.open) == ("UNEXPECTED_FAILURE",)
    assert "initialize" not in bench.module.calls


# --- compte --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "changed",
    [{"login": 1}, {"server": "Other"}, {"trade_mode": 2}, {"leverage": 1000}, {"margin_mode": 0}, {"currency": "EUR"}],
)
def test_another_account_stops_before_and_during(changed: dict[str, Any]) -> None:
    first = Bench()
    first.module.account_override.update(changed)
    assert reasons(first.observation.open)
    second = Bench()
    second.observation.open()
    assert reasons(lambda: second.observation.batch(lambda _: second.module.account_override.update(changed)))


@pytest.mark.parametrize(("allowed", "text"), [(True, "présents"), (False, "absents")])
def test_account_rights_are_reported_as_they_are(allowed: bool, text: str) -> None:
    facts = Bench(trade_allowed=allowed).observation.open()
    assert facts.account_trade_allowed is allowed
    assert facts.trading_rights == f"droits de négociation {text}"
    assert facts.authentication == "mot de passe principal déclaré par le propriétaire, non prouvé par l'API"
    assert facts.data_origin is DataOrigin.SIMULATED
    assert str(LOGIN) not in repr(facts)


# --- rien d'ouvert, rien de nouveau --------------------------------------------------------------------------------


def _open_position(bench: Bench) -> None:
    bench.module.broker.inject_position(symbol=FX, side=Side.BUY, volume=Decimal("0.01"))


def test_an_open_position_stops_before_and_during(bench: Bench) -> None:
    bench.observation.open()
    assert "POSITION_OPEN" in reasons(lambda: bench.observation.batch(lambda _: _open_position(bench)))
    other = Bench()
    _open_position(other)
    assert "POSITION_OPEN" in reasons(other.observation.open)


@pytest.mark.parametrize(
    ("function", "reason"),
    [
        ("orders_get", "ORDER_PENDING"),
        ("history_orders_get", "NEW_HISTORY"),
        ("history_deals_get", "NEW_HISTORY"),
    ],
)
def test_new_activity_during_a_batch_stops(monkeypatch: pytest.MonkeyPatch, function: str, reason: str) -> None:
    """Un ordre passé puis annulé, ou une position ouverte puis fermée pendant le lot, laisse une trace."""
    seen: list[Any] = []
    original = getattr(Module, function)
    monkeypatch.setattr(Module, function, lambda self, *a, **k: (*original(self, *a, **k), *seen))
    bench = Bench()  # après la substitution : le mode garde les fonctions lues à sa construction
    bench.observation.open()
    entry = type("Row", (), {"ticket": 7})()
    assert reasons(lambda: bench.observation.batch(lambda _: seen.append(entry))) == (reason,)


def test_old_history_is_not_new_activity(monkeypatch: pytest.MonkeyPatch) -> None:
    entry = type("Row", (), {"ticket": 7})()
    monkeypatch.setattr(Module, "history_deals_get", lambda *_: (entry,))
    bench = Bench()
    bench.observation.open()
    assert FX in bench.observation.batch(lambda market: market.names())


# --- lecture du marché ---------------------------------------------------------------------------------------------


def _ended(bench: Bench, shutdowns: int = 1) -> None:
    """Détachée une fois pour toutes : ni nouveau rattachement, ni nouveau lot, et ``close`` n'y change rien."""
    attached = bench.module.calls.count("initialize")
    assert bench.module.calls.count("shutdown") == shutdowns
    assert reasons(bench.observation.open) == ("ALREADY_STOPPED",)
    assert reasons(lambda: bench.observation.batch(lambda m: m.names())) == ("ALREADY_STOPPED",)
    bench.observation.close()
    assert bench.module.calls.count("initialize") == attached
    assert bench.module.calls.count("shutdown") == shutdowns


def _fails(*_: Any, **__: Any) -> Any:
    raise RuntimeError(f"compte {LOGIN} sur {SERVER}")


def _break(bench: Bench, where: str) -> None:
    """Une panne imprévue dans les contrôles : champ absent, budget, poste ou appel qui lève."""
    if where == "field":
        bench.module.account_gone = frozenset({"margin_so_mode"})
    elif where == "budget":
        bench.limiter.acquire = _fails  # type: ignore[method-assign]
    elif where == "ports":
        bench.machine.open_ports = _fails  # type: ignore[method-assign]
    elif where == "terminals":
        bench.machine.running_terminals = _fails  # type: ignore[method-assign]
    else:
        bench.module.raising = where


FAULTS = ("field", "budget", "ports", "terminals", *STATE_FUNCTIONS)


@pytest.mark.parametrize("where", [*FAULTS, "initialize"])
def test_any_failure_while_attaching_ends_the_observation(bench: Bench, where: str) -> None:
    _break(bench, where)
    assert reasons(bench.observation.open) == ("UNEXPECTED_FAILURE",)
    never_attached = where in ("budget", "ports", "terminals")
    _ended(bench, shutdowns=0 if never_attached else 1)


@pytest.mark.parametrize("where", FAULTS)
@pytest.mark.parametrize("moment", ["before", "after"])
def test_any_failure_around_a_batch_ends_the_observation(bench: Bench, where: str, moment: str) -> None:
    bench.observation.open()
    if moment == "before":
        _break(bench, where)
    assert reasons(lambda: bench.observation.batch(lambda _: _break(bench, where))) == ("UNEXPECTED_FAILURE",)
    _ended(bench)


def test_a_reader_that_fails_ends_the_observation(bench: Bench) -> None:
    bench.observation.open()
    assert reasons(lambda: bench.observation.batch(_fails)) == ("READER_FAILED",)
    _ended(bench)


def test_an_interruption_ends_the_observation_and_goes_through(bench: Bench) -> None:
    bench.observation.open()

    def read(_: MarketReads) -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        bench.observation.batch(read)
    _ended(bench)


def test_a_failing_shutdown_never_hides_the_stop(bench: Bench) -> None:
    bench.observation.open()
    bench.module.raising = "shutdown"
    bench.module.terminal["trade_allowed"] = True
    assert reasons(lambda: bench.observation.batch(lambda m: m.names())) == ("TERMINAL_ALGO_TRADING_NOT_OFF",)
    _ended(bench)
    other = Bench()
    other.observation.open()
    other.module.raising = "shutdown"
    other.observation.close()
    _ended(other)


def test_a_batch_needs_an_open_session(bench: Bench) -> None:
    assert reasons(lambda: bench.observation.batch(lambda m: m.names())) == ("NOT_OPEN",)
    assert bench.module.calls == []


def test_a_hidden_symbol_gets_no_price(bench: Bench) -> None:
    """``symbol_select`` modifierait l'observation du marché : seul un symbole déjà visible donne un prix."""
    bench.observation.open()
    info = bench.module.broker.symbol_info(FX)
    hidden = dataclasses.replace(info, visible=False)
    original = bench.module.broker.symbol_info
    bench.module.broker.symbol_info = lambda symbol: hidden if symbol == FX else original(symbol)  # type: ignore[method-assign]
    assert bench.observation.batch(lambda market: market.tick(FX)) is None
    assert "symbol_info_tick" not in bench.module.calls


def test_every_call_takes_a_request_from_the_budget(bench: Bench) -> None:
    taken: list[str] = []
    original = bench.limiter.acquire

    def acquire(category: Any, symbol: str | None = None, *, for_exit: bool = False) -> float:
        taken.append(str(category))
        return original(category, symbol, for_exit=for_exit)

    bench.limiter.acquire = acquire  # type: ignore[method-assign]
    bench.observation.open()
    bench.observation.batch(lambda market: (market.names(), market.symbol(FX), market.tick(FX)))
    counted = [c for c in bench.module.calls if c not in SESSION_FUNCTIONS]
    assert len(taken) == len(counted) + 1  # le rattachement compte aussi
