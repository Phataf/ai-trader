"""Le jugement des entrées compare par instrument déclaré : la déclaration est obligatoire et parvient aux règles."""

from __future__ import annotations

import ast
import inspect
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from structlog.testing import capture_logs

from tests.control_service_support import GOLD, PLENTY, SILVER, A, B, World, accounts_of, entry_intent, keeper_of
from tests.factories import NOW
from tests.factories import account as snapshot
from tests.simulated_service_support import Bench
from tests.unit.test_compliance_rules import POLICY, FakeBudget, position
from traderia.control.compliance import rules
from traderia.control.compliance.instruments import DeclaredInstruments
from traderia.control_service.judge import EntryJudge, JudgeSettings
from traderia.control_service.outcomes import Judged
from traderia.control_service.simulated_run import Phase
from traderia.core.contracts import Side
from traderia.core.contracts.enums import CommandStatus
from traderia.core.provenance import EnvironmentKind

pytestmark = pytest.mark.unit

FILLED = CommandStatus.FILLED
METAL, OTHER_METAL = "metal:XAU/USD", "metal:XAG/USD"
ONE_INSTRUMENT = DeclaredInstruments({ref: {GOLD: METAL, SILVER: METAL} for ref in (A, B)})
TWO_INSTRUMENTS = DeclaredInstruments({ref: {GOLD: METAL, SILVER: OTHER_METAL} for ref in (A, B)})
SESSIONS = ("sim-s01", "sim-s02", "sim-s03", "sim-s04")
SRC = Path(__file__).resolve().parents[2] / "src" / "traderia"
ASSEMBLY = "compliance_context"
BUILDERS = {ASSEMBLY, "ComplianceContext"}


def parts(world: World) -> dict[str, Any]:
    """Tout ce que demande le jugement, sauf la déclaration des instruments."""
    return {
        "accounts": accounts_of((A, B)),
        "broker": world,
        "control": world,
        "statuses": world,
        "horizons": world,
        "owner_keys": {},
        "register": keeper_of(world),
        "budget": FakeBudget(PLENTY),
        "clock": world.clock,
        "settings": JudgeSettings(environment=EnvironmentKind.SIMULATION, policy=POLICY),
    }


def judged(world: World, instruments: DeclaredInstruments, **over: Any) -> Judged:
    result = EntryJudge(**parts(world), instruments=instruments).judge(entry_intent(world, **over))
    assert isinstance(result, Judged), result
    return result


def failed(result: Judged) -> set[str]:
    return {check.rule_id for check in result.compliance.checks if not check.passed}


def forgotten(source: str) -> list[int]:
    """Lignes où le contexte de conformité est construit, transmis ou renommé sans déclaration explicite."""
    tree = ast.parse(source)
    lines: list[int] = []
    called: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            lines += [node.lineno for name in node.names if name.name in BUILDERS and name.asname is not None]
        elif isinstance(node, ast.Call) and _name(node.func) in BUILDERS:
            called.add(id(node.func))
            given = {key.arg: _name(key.value) for key in node.keywords}
            if given.get("instruments", "EXACT_NAMES") == "EXACT_NAMES":
                lines.append(node.lineno)
    lines += [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Name | ast.Attribute) and _name(node) == ASSEMBLY and id(node) not in called
    ]
    return lines


def _name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    return node.attr if isinstance(node, ast.Attribute) else None


# --- le câblage -------------------------------------------------------------------------------------------------------


def test_a_judge_built_without_the_declaration_fails_at_construction() -> None:
    assert inspect.signature(EntryJudge).parameters["instruments"].default is inspect.Parameter.empty
    with pytest.raises(TypeError, match="instruments"):
        EntryJudge(**parts(World()))


def test_every_caller_in_the_code_gives_the_declaration() -> None:
    """Les règles pures gardent une comparaison par nom par défaut ; aucun appelant du code ne doit en hériter."""
    seen = {path.relative_to(SRC).as_posix(): forgotten(path.read_text(encoding="utf-8")) for path in SRC.rglob("*.py")}
    assert {name: lines for name, lines in seen.items() if lines} == {}
    by_name = {
        path.relative_to(SRC).as_posix()
        for path in SRC.rglob("*.py")
        if "EXACT_NAMES" in path.read_text(encoding="utf-8")
    }
    assert {name.rpartition("/")[0] for name in by_name} == {"control/compliance"}


@pytest.mark.parametrize(
    ("source", "caught"),
    [
        ("compliance_context(intent=i, instruments=declared)", False),
        ("ComplianceContext(now=now, instruments=declared)", False),
        ("def f(ctx: ComplianceContext) -> ComplianceContext: ...", False),
        ("compliance_context(intent=i)", True),
        ("assemble.compliance_context(intent=i)", True),
        ("compliance_context(intent=i, **pieces)", True),
        ("compliance_context(intent=i, instruments=EXACT_NAMES)", True),
        ("ComplianceContext(now=now)", True),
        ("partial(compliance_context, intent=i)", True),
        ("from traderia.control.compliance.assemble import compliance_context as build", True),
    ],
)
def test_a_caller_without_the_declaration_would_be_seen(source: str, caught: bool) -> None:
    """Témoin de l'essai précédent : il voit chaque forme d'oubli, et elle seule."""
    assert bool(forgotten(source)) is caught


def test_the_declaration_reaches_the_rules_of_the_account() -> None:
    selling: dict[str, Any] = {"side": Side.SELL, "stop_loss": Decimal("4570"), "take_profit": Decimal("4500")}
    for instruments, refused in ((ONE_INSTRUMENT, True), (TWO_INSTRUMENTS, False)):
        world = World()
        judged(world, instruments)  # une première décision inscrit l'état du registre
        world.open(symbol=SILVER, side=Side.BUY, profit=Decimal("3"))
        world.clock.advance(5)
        result = judged(world, instruments, **selling)
        assert (rules.RULE_SAME_ACCOUNT_HEDGING in failed(result)) is refused


def test_the_declaration_reaches_the_rules_between_accounts() -> None:
    held = position(symbol=SILVER, side=Side.SELL, profit=Decimal("3"))
    for instruments, warned in ((ONE_INSTRUMENT, True), (TWO_INSTRUMENTS, False)):
        world = World(over={"other_accounts": (snapshot(account_ref=B, captured_at=NOW, positions=(held,)),)})
        result = judged(world, instruments)
        (check,) = [c for c in result.compliance.checks if c.rule_id == rules.RULE_INTER_ACCOUNT]
        assert check.passed and bool(check.detail) is warned


# --- le service simulé ------------------------------------------------------------------------------------------------


@pytest.fixture
def bench(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Bench:
    return Bench(monkeypatch, tmp_path)


def refusals(logs: list[Any]) -> list[list[str]]:
    return [entry["failed_rules"] for entry in logs if entry["event"] == "compliance_decision"]


def test_the_parametrized_sessions_are_all_the_declared_ones(bench: Bench) -> None:
    assert tuple(sorted(bench.settings.sessions)) == SESSIONS


@pytest.mark.parametrize("session", SESSIONS)
def test_each_declared_session_still_opens_a_position(bench: Bench, session: str) -> None:
    bench.sign(session)
    running = bench.service().start(session)
    bench.run(running, 2)
    bench.publish(session)
    bench.run(running, 2)
    assert bench.statuses(session) == [("order", FILLED)]
    assert len(running.account.broker.positions()) == 1
    running.close()


def test_an_undeclared_symbol_opens_nothing(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    (session, *_) = SESSIONS
    bench.sign(session)
    running = bench.service().start(session)
    monkeypatch.setattr(running.account.judge, "_instruments", DeclaredInstruments({}))
    bench.run(running, 2)
    bench.publish(session)
    with capture_logs() as logs:
        bench.run(running, 2)
    (rules_failed,) = refusals(logs)
    assert rules_failed == [rules.RULE_INSTRUMENT]  # elle seule : tout le reste acceptait
    assert bench.statuses(session) == [] and running.account.broker.positions() == ()
    running.close()


def test_a_declaration_withdrawn_under_an_open_position_refuses_entries_and_lets_exits_go(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    (session, *_) = SESSIONS
    bench.sign(session)
    running = bench.service().start(session)
    bench.run(running, 2)
    bench.publish(session)
    bench.run(running, 2)
    monkeypatch.setattr(running.account.judge, "_instruments", DeclaredInstruments({}))

    bench.clock.advance(timedelta(minutes=1).total_seconds())
    bench.publish(session)
    with capture_logs() as logs:
        bench.run(running, 2)
    assert all(rules.RULE_INSTRUMENT in failed_rules for failed_rules in refusals(logs)) and refusals(logs)
    assert bench.statuses(session) == [("order", FILLED)]

    running.account.stop.ask()
    states = bench.run(running, 6)
    assert states[-1].phase is Phase.ENDED and running.account.broker.positions() == ()
    assert bench.statuses(session) == [("order", FILLED), ("management", FILLED)]
    running.close()
