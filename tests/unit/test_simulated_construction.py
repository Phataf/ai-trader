"""Seul l'assemblage simulé construit les pièces de la boucle simulée (ADR 0044).

``MandateExits`` et ``SignedExitSender`` ne vérifient pas eux-mêmes le type de la base : l'un applique un mandat même
expiré, l'autre retient une fermeture que l'avis fait attendre. Le premier choix vaut aussi sur XM (ADR 0058,
question 3) : ``runtime/xm_exits.py`` reçoit la pièce, sans la construire. Le second n'est admis, à ce jour, que dans la
simulation : l'assemblage du service XM devra le demander à son tour. La garde est donc ici : liste fermée des modules
de ``src`` qui les nomment, et un seul qui les construit. ``open_simulation`` a déjà refusé toute autre base avant que
l'assemblage ne commence (``test_runtime_simulation_scope.py``).

La portée elle-même se construit avec quatre faits que l'appelant lui donne : un seul module les lit et la construit.
Ce qui en dépend, le contrôle d'entrée sans gardien, le règlement des issues, le statut et la clé éphémère, ne naît que
dans l'assemblage.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SRC = Path(__file__).resolve().parents[2] / "src" / "traderia"
ASSEMBLY = "runtime/simulated_service.py"
SCOPE_READER = "runtime/simulated_scope.py"
SCOPE = "control/simulation.py"
PIECES = {  # la classe ou la fonction, et le module qui la définit
    "MandateExits": "control_service/mandate_exits.py",
    "SignedExitSender": "runtime/exit_sending.py",
    "SignedEntrySender": "runtime/entry_sending.py",
    "SimulatedAccountLoop": "control_service/loop.py",
    "SimulationScope": SCOPE,
    "SimulationStatus": SCOPE,
    "ephemeral_keyring": SCOPE,
    "SimulationEntryGate": "mt5/simulation_gate.py",
    "UnknownOutcomes": "mt5/simulation_settling.py",
}
BUILDERS = {**dict.fromkeys(PIECES, ASSEMBLY), "SimulationScope": SCOPE_READER}
RECEIVERS = {  # reçoivent la pièce déjà construite : un type d'argument ou de champ, jamais un appel
    "MandateExits": {"control_service/session_closing.py", "runtime/xm_exits.py"},
    "SignedExitSender": {"runtime/simulated_steps.py"},
    "SignedEntrySender": {"runtime/simulated_steps.py"},
    "SimulatedAccountLoop": set[str](),
    "SimulationScope": {"mt5/simulation_gate.py", "mt5/simulation_settling.py", "runtime/simulated_stores.py"},
    "SimulationStatus": {
        "control/risk/assemble.py",
        "control/risk/engine.py",
        "control/risk/rules.py",
        "control_service/ports.py",
        "control_service/simulated_entries.py",
    },
    "ephemeral_keyring": set[str](),
    "SimulationEntryGate": set[str](),
    "UnknownOutcomes": {"runtime/simulated_steps.py"},
}


def names(tree: ast.AST) -> set[str]:
    """Tout nom lu, importé (même renommé) ou pris comme attribut ; un texte ou une annotation en texte aussi."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
        elif isinstance(node, ast.alias):
            found.add(node.name.rpartition(".")[2])
        elif isinstance(node, ast.ClassDef | ast.FunctionDef):
            found |= {node.name} & set(PIECES)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            found |= {node.value} & set(PIECES)
    return found


def defined(tree: ast.AST) -> set[str]:
    return {node.name for node in ast.walk(tree) if isinstance(node, ast.ClassDef | ast.FunctionDef)}


def called(tree: ast.AST) -> set[str]:
    return set().union(*(names(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)), set())


def modules_naming(piece: str) -> dict[str, ast.AST]:
    texts = {path.relative_to(SRC).as_posix(): path.read_text("utf-8") for path in SRC.rglob("*.py")}
    trees = {name: ast.parse(text) for name, text in texts.items() if piece in text}
    return {name: tree for name, tree in trees.items() if piece in names(tree)}


@pytest.mark.parametrize("piece", sorted(PIECES))
def test_only_the_simulated_assembly_builds_this_piece(piece: str) -> None:
    naming = modules_naming(piece)
    assert piece in defined(naming[PIECES[piece]])
    assert set(naming) - {PIECES[piece]} == {BUILDERS[piece]} | RECEIVERS[piece]
    assert {name for name, tree in naming.items() if piece in called(tree)} == {BUILDERS[piece]}


@pytest.mark.parametrize(
    "text",
    [
        "from traderia.control_service.mandate_exits import MandateExits as Other",
        "from traderia.control_service import mandate_exits\nmandate_exits.MandateExits()",
        "import importlib\ngetattr(importlib.import_module('x'), 'MandateExits')",
    ],
    ids=["renamed", "attribute", "by-text"],
)
def test_the_guard_sees_the_roundabout_ways(text: str) -> None:
    assert "MandateExits" in names(ast.parse(text))
