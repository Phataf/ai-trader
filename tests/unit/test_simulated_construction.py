"""Seul un assemblage construit les pièces de la boucle simulée (ADR 0044) ; le service XM en construit trois.

``MandateExits`` et ``SignedExitSender`` ne vérifient pas eux-mêmes le type de la base : l'un applique un mandat même
expiré, l'autre retient une fermeture que l'avis fait attendre. Les deux choix valent aussi sur XM : le premier par
l'ADR 0058, question 3, le second accepté à part. ``runtime/xm_assembly.py`` construit donc ces deux pièces.
``SignedEntrySender`` ne vérifie pas non plus la base : ``runtime/xm_intents.py`` le construit pour XM. Aucune autre
pièce ne s'y ajoute. La garde est ici : liste fermée des modules de ``src`` qui les nomment, et de ceux qui les
construisent.
``open_simulation``, ou ``open_development`` pour le service XM, a déjà refusé toute autre base avant que l'assemblage
ne commence (``test_runtime_simulation_scope.py``, ``test_xm_development_scope.py``).

La portée elle-même se construit avec quatre faits que l'appelant lui donne : un seul module les lit et la construit.
Ce qui en dépend, le contrôle d'entrée sans gardien, le règlement des issues, le statut et la clé éphémère, ne naît que
dans l'assemblage simulé.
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
XM_ASSEMBLY = "runtime/xm_assembly.py"
BUILT_FOR_XM = {
    "MandateExits": XM_ASSEMBLY,
    "SignedExitSender": XM_ASSEMBLY,
    "SignedEntrySender": "runtime/xm_intents.py",
}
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
def test_only_an_assembly_builds_this_piece(piece: str) -> None:
    naming = modules_naming(piece)
    builders = {BUILDERS[piece]} | ({BUILT_FOR_XM[piece]} if piece in BUILT_FOR_XM else set())
    assert piece in defined(naming[PIECES[piece]])
    assert set(naming) - {PIECES[piece]} == builders | RECEIVERS[piece]
    assert {name for name, tree in naming.items() if piece in called(tree)} == builders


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
