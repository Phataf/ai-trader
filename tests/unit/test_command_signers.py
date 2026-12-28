"""Une fermeture ne se signe que dans ``ExitIssuer.issue``, qui relit d'abord toutes les précédentes (ADR 0048).

``next_step`` seul dirait « à signer » dès l'échéance d'une fermeture jamais prise. L'émetteur la retient tant que
``EXPIRED`` n'est pas écrit : un second endroit qui signerait une commande de gestion perdrait cette garantie. La garde
lit donc tout ``src`` et ``scripts``, et tient trois listes fermées, une par étape de la signature.

Toute mention du nom compte, pas seulement un appel : un import renommé, une méthode gardée dans une variable, un nom
écrit en texte pour ``getattr``. **Elle ne voit pas un nom construit pendant l'exécution**, par morceaux par exemple.

Un nouvel endroit s'ajoute ici avec sa raison ; un futur déplacement de stop signera lui aussi une commande de gestion.
"""

from __future__ import annotations

import ast
import re
from collections import Counter
from collections.abc import Iterator, Mapping
from functools import cache
from pathlib import Path
from typing import Final

import pytest

pytestmark = pytest.mark.unit

ROOT: Final = Path(__file__).resolve().parents[2]
SRC: Final = "src/traderia"
HMAC, SIGN, ASSEMBLE = "hmac_sign", "sign", "assemble_exit_command"
ONLY: Final[Mapping[str, tuple[str, ...]]] = {
    HMAC: (
        f"{SRC}/control/keys.py",  # l'import
        f"{SRC}/control/keys.py:HmacKeyRing.sign",
        f"{SRC}/core/signing.py",  # ``__all__``
    ),
    SIGN: (
        f"{SRC}/cli/app.py:doc_sign",  # le nom d'une commande de la console, pour les documents du propriétaire
        f"{SRC}/control/commands.py:assemble_order_command",  # les entrées
        f"{SRC}/control/exit_issuance.py:assemble_exit_command",
        f"{SRC}/core/signing.py:seal",  # documents, clé Ed25519 : aucune commande
        f"{SRC}/storage/checkpoints.py:sign_checkpoint",  # points de contrôle, clé Ed25519 : aucune commande
    ),
    ASSEMBLE: (f"{SRC}/control/exit_issuance.py:ExitIssuer.issue",),
}
KEYS, ISSUANCE, ELSEWHERE = f"{SRC}/control/keys.py", f"{SRC}/control/exit_issuance.py", f"{SRC}/runtime/ailleurs.py"


@cache
def sources() -> Mapping[str, str]:
    files = [path for folder in (ROOT / SRC, ROOT / "scripts") for path in folder.rglob("*.py")]
    return {path.relative_to(ROOT).as_posix(): path.read_text("utf-8") for path in files}


def named(node: ast.AST, name: str) -> bool:
    if isinstance(node, ast.Attribute):
        return node.attr == name
    if isinstance(node, ast.Constant):
        return bool(node.value == name)
    if isinstance(node, ast.alias):
        return node.name.rpartition(".")[2] == name
    return isinstance(node, ast.Name) and node.id == name != SIGN  # « sign » est aussi une variable : le signe


def within(node: ast.AST, name: str, place: str) -> Iterator[str]:
    """Chaque mention, par la fonction ou la méthode qui la contient."""
    if named(node, name):
        yield place
    if isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
        place = f"{place}{'.' if ':' in place else ':'}{node.name}"
    for child in ast.iter_child_nodes(node):
        yield from within(child, name, place)


def places(name: str, texts: Mapping[str, str]) -> Counter[str]:
    word = re.compile(rf"\b{name}\b")
    return Counter(
        place for module, text in texts.items() if word.search(text) for place in within(ast.parse(text), name, module)
    )


@pytest.mark.parametrize("name", sorted(ONLY))
def test_each_step_of_a_signature_has_its_only_places(name: str) -> None:
    assert places(name, sources()) == Counter(ONLY[name])


@pytest.mark.parametrize(
    ("name", "module", "text"),
    [
        pytest.param(
            HMAC, ELSEWHERE, "from traderia.core.signing import hmac_sign as f\nf(command, key)", id="hmac-renommee"
        ),
        pytest.param(
            HMAC, ELSEWHERE, "from traderia.core import signing as s\ns.hmac_sign(command, key)", id="hmac-module"
        ),
        pytest.param(HMAC, KEYS, "def quick(model, key):\n    return hmac_sign(model, key)", id="hmac-trousseau"),
        pytest.param(SIGN, ELSEWHERE, "def quick(ring, command):\n    return ring.sign(command)", id="signe-ailleurs"),
        pytest.param(SIGN, ELSEWHERE, "f = ring.sign\nf(command)", id="signe-variable"),
        pytest.param(SIGN, ELSEWHERE, "getattr(ring, 'sign')(command)", id="signe-texte"),
        pytest.param(SIGN, ISSUANCE, "def quick(ring, command):\n    return ring.sign(command)", id="signe-emetteur"),
        pytest.param(
            ASSEMBLE,
            ELSEWHERE,
            "from traderia.control.exit_issuance import assemble_exit_command as f\nf(request)",
            id="assemble-renommee",
        ),
        pytest.param(
            ASSEMBLE, ELSEWHERE, "import traderia.control.exit_issuance as e\ne.assemble_exit_command()", id="assemble"
        ),
        pytest.param(ASSEMBLE, ISSUANCE, "def quick():\n    return assemble_exit_command()", id="assemble-emetteur"),
    ],
)
def test_one_more_place_is_seen(name: str, module: str, text: str) -> None:
    changed = {**sources(), module: f"{sources().get(module, '')}\n\n{text}\n"}
    [added] = places(name, changed) - Counter(ONLY[name])
    assert added.startswith(module)
