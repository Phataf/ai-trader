"""La page d'exploitation du service XM nomme chaque ligne critique que ce service peut écrire, et chaque étape refusée.

Les modules se trouvent par leurs imports, depuis le service et son assemblage : une pièce ajoutée est donc lue sans
que personne n'y pense. Un nom que l'essai ne sait pas lire le fait échouer, au lieu de passer sous silence.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from traderia.control.unprotected import StopFault
from traderia.control_service.xm_start import StartStep

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "src"
RUNBOOK = ROOT / "docs" / "runbook"
STARTS = ("traderia.runtime.xm_service", "traderia.runtime.xm_assembly")
READ = ("traderia.runtime.", "traderia.control_service.", "traderia.control.", "traderia.mt5.", "traderia.storage.")
EVENT = re.compile(r"[a-z0-9_]+(\.[a-z_]+)?")

# Noms composés dans le code, avec ce qu'ils peuvent valoir.
COMPOSED = {
    "traderia.control_service.stop_exits": {f"stop_exits.{fault.value.lower()}" for fault in StopFault},
}
# Des modules de la simulation : le service XM leur prend un type ou une fonction, jamais la pièce qui écrit ces lignes.
SIMULATION = frozenset(
    {
        "traderia.control_service.loop",
        "traderia.runtime.entry_sending",
        "traderia.runtime.simulated_facts",
        "traderia.runtime.simulated_scope",
        "traderia.storage.db.simulation_lock",
    }
)
# Nom calculé d'après l'état de la commande : ses valeurs sont dans la page du journal des commandes.
COMMAND_JOURNAL = "traderia.storage.db.command_journal"


def _file(module: str) -> Path | None:
    path = SOURCE.joinpath(*module.split("."))
    return next((one for one in (path.with_suffix(".py"), path / "__init__.py") if one.is_file()), None)


def _imported(module: str, file: Path, tree: ast.Module) -> Iterator[str]:
    package = module if file.name == "__init__.py" else module.rpartition(".")[0]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            parts = package.split(".")
            base = ".".join(parts[: len(parts) - node.level + 1]) if node.level else ""
            name = ".".join(part for part in (base, node.module) if part)
            yield name
            yield from (f"{name}.{alias.name}" for alias in node.names)


def _service_modules() -> dict[str, ast.Module]:
    found: dict[str, ast.Module] = {}
    waiting = list(STARTS)
    while waiting:
        module = waiting.pop()
        file = _file(module)
        if module in found or file is None or not module.startswith(READ):
            continue
        found[module] = ast.parse(file.read_text(encoding="utf-8"))
        waiting.extend(_imported(module, file, found[module]))
    return found


def _constants(tree: ast.Module) -> dict[str, str]:
    named: dict[str, str] = {}
    for node in tree.body:
        match node:
            case ast.AnnAssign(target=ast.Name(id=name), value=ast.Constant(value=str(text))):
                named[name] = text
            case _:
                pass
    return named


def _critical_calls(module: str, tree: ast.Module) -> Iterator[ast.expr]:
    """``_log.critical(...)``, et l'appel d'une variable qui l'a pris : ``tell = _log.warning if busy else
    _log.critical``. Pris d'une autre façon, il échapperait à la page : l'essai échoue."""
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    called = {id(call.func) for call in calls}
    taken = {id(node): node.lineno for node in _critical(tree) if id(node) not in called}
    tellers = set[str]()
    for node in ast.walk(tree):
        match node:
            case ast.Assign(targets=[ast.Name(id=name)], value=value):
                choices = [value.body, value.orelse] if isinstance(value, ast.IfExp) else [value]
                held = [id(one) for one in choices if id(one) in taken]
                tellers |= {name} if held else set()
                taken = {one: line for one, line in taken.items() if one not in held}
            case _:
                pass
    assert taken == {}, f"{module} : « critical » pris sans être appelé, lignes {sorted(taken.values())}"
    for call in calls:
        match call.func:
            case ast.Attribute(attr="critical"):
                yield call.args[0]
            case ast.Name(id=name) if name in tellers:
                yield call.args[0]
            case _:
                pass


def _critical(tree: ast.AST) -> Iterator[ast.Attribute]:
    return (node for node in ast.walk(tree) if isinstance(node, ast.Attribute) and node.attr == "critical")


def _events(module: str, tree: ast.Module) -> set[str]:
    """Un nom relayé par une variable vaut tous les noms d'événement que le module déclare."""
    constants, events = _constants(tree), set[str]()
    for name in _critical_calls(module, tree):
        if isinstance(name, ast.Constant) and isinstance(name.value, str):
            events.add(name.value)
        elif isinstance(name, ast.Name) and name.id in constants:
            events.add(constants[name.id])
        elif module != COMMAND_JOURNAL:
            relayed = {value for value in constants.values() if "." in value and EVENT.fullmatch(value)}
            relayed |= COMPOSED.get(module, set())
            assert relayed, f"{module} : nom d'événement critique illisible, ligne {name.lineno}"
            events |= relayed
    return events


def _written() -> dict[str, str]:
    ours = {module: tree for module, tree in _service_modules().items() if module not in SIMULATION}
    return {event: module for module, tree in ours.items() for event in _events(module, tree)}


def _named_on(page: str) -> set[str]:
    return set(re.findall(r"`([A-Za-z0-9_.]+)`", (RUNBOOK / page).read_text(encoding="utf-8")))


def test_the_page_names_every_critical_line_of_the_service() -> None:
    named = _named_on("service-xm.md") | _named_on("journal-des-commandes.md")
    written = _written()
    known = {"xm_loop.halted", "xm_service.start_refused", "stop_exits.unexplained", "runtime.exit_signing_failed"}
    assert known <= set(written)
    assert {event: module for event, module in written.items() if event not in named} == {}


def test_the_page_names_no_event_that_does_not_exist() -> None:
    source = "\n".join(path.read_text(encoding="utf-8") for path in (SOURCE / "traderia").rglob("*.py"))
    composed = {event for events in COMPOSED.values() for event in events}
    page = (RUNBOOK / "service-xm.md").read_text(encoding="utf-8")
    shown = set(re.findall(r"^\| ([^|]+) \|", page, flags=re.MULTILINE))
    events = {event for cell in shown for event in re.findall(r"`([a-z0-9_]+(?:\.[a-z_]+)?)`", cell)}
    assert events
    assert {event for event in events if f'"{event}"' not in source and event not in composed} == set()


def test_the_page_names_every_step_that_can_refuse() -> None:
    assert {step.value for step in StartStep} <= _named_on("service-xm.md")


@pytest.mark.parametrize(
    "source",
    ["later = [_log.critical]", "tell(_log.critical, 1)", "self.tell = _log.critical", "later = lambda: _log.critical"],
    ids=["liste", "argument", "attribut", "fonction"],
)
def test_a_critical_line_taken_in_another_way_fails_the_reading(source: str) -> None:
    """Un nom que l'essai ne sait pas suivre ne doit jamais passer sous silence."""
    with pytest.raises(AssertionError):
        list(_critical_calls("essai", ast.parse(source)))


def test_a_line_told_through_a_variable_is_read() -> None:
    source = "tell = _log.warning if busy else _log.critical\ntell('un.nom', count=1)\n"
    [name] = _critical_calls("essai", ast.parse(source))
    assert ast.unparse(name) == "'un.nom'"
