"""Aucun paquet hors du connecteur n'atteint l'envoi réel d'ordres (ADR 0058, § 3, barrière 4).

Le vingt et unième contrat ``import-linter`` porte la règle, imports indirects compris. Ces essais gardent le contrat
lui-même, et ce que l'outil ne voit pas :

1. un paquet oublié dans la liste ;
2. un sous-dossier sans ``__init__.py``, que l'outil ne lit pas ;
3. un ``setup.cfg`` ou un ``.importlinter`` à la racine, lu avant ``pyproject.toml`` ;
4. du code dans ``traderia/__init__.py``, ou un module posé à côté ;
5. un import dans ``traderia/mt5/__init__.py``, exécuté sans que l'outil le note ;
6. un chargement par le nom, ou un sous-processus ;
7. du code hors de ``src/traderia``.

Chaque contrôle est une fonction qui rend ce qu'elle refuse. Elle passe sur le dépôt, et un témoin la montre qui
refuse sur une copie factice.

**Limite.** ``traderia.mt5`` reste hors du contrat : c'est lui qui envoie. Seule la liste fermée de ses modules qui
importent l'adaptateur le surveille.
"""

from __future__ import annotations

import ast
import configparser
import tomllib
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Final

import pytest

pytestmark = pytest.mark.unit

ROOT: Final = Path(__file__).resolve().parents[2]
NAME: Final = "Aucun paquet hors du connecteur n'atteint l'envoi réel d'ordres (ADR 0058)"
SEND: Final = ("traderia.mt5.adapter", "traderia.mt5.official")
CONNECTOR: Final = "traderia.mt5"

REACH_THE_ADAPTER: Final = frozenset(
    {
        "adapter",
        "d12_launch",
        "feed",
        "histo_launch",
        "observation",
        "observation_launch",
        "r_symbol_launch",
        "service",
    }
)
"""Modules du connecteur qui importent l'adaptateur ou le module officiel. Un nom de plus se demande au propriétaire ;
un nom de moins resserre la règle."""

SUBPROCESSES: Final = frozenset({"cli/db.py", "lab/registry/reproducibility.py", "storage/db/backup.py"})
MIGRATIONS: Final = "storage/db/migrations/"
"""Une migration relit parfois la précédente par son chemin. Admises en groupe, tant qu'aucune ne nomme ``mt5``."""

BY_NAME: Final = frozenset({"import_module", "__import__", "runpy", "run_module", "run_path", "exec", "eval"})
FROM_A_PATH: Final = frozenset(
    {"spec_from_file_location", "exec_module", "SourceFileLoader", "spec_from_loader", "find_spec", "load_module"}
)
PROCESSES: Final = frozenset(
    {"subprocess", "multiprocessing", "popen", "startfile", "create_subprocess_exec", "create_subprocess_shell"}
    | {"ProcessPoolExecutor", "posix_spawn", "posix_spawnp", "fork"}
    | {f"{verb}{form}" for verb in ("exec", "spawn") for form in ("l", "le", "lp", "lpe", "v", "ve", "vp", "vpe")}
)
ORDER_CALLS: Final = {"order_send": 3, "order_check": 3}
"""Dans l'adaptateur seul : la signature du module, l'appel, et l'étiquette d'un échec ou du journal."""


# --- lecture ----------------------------------------------------------------------------------------------------------


def _package(root: Path) -> Path:
    return root / "src" / "traderia"


def _sources(folder: Path) -> list[Path]:
    return sorted(p for p in folder.rglob("*.py") if "__pycache__" not in p.parts)


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def _imports(tree: ast.Module) -> Iterator[ast.Import | ast.ImportFrom]:
    return (node for node in ast.walk(tree) if isinstance(node, ast.Import | ast.ImportFrom))


def _named(tree: ast.Module) -> Iterator[str]:
    """Tout nom employé : variable, attribut, import. Un nom rangé dans une chaîne n'en est pas un."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            yield node.id
        elif isinstance(node, ast.Attribute):
            yield node.attr
        elif isinstance(node, ast.Import):
            yield from (part for alias in node.names for part in alias.name.split("."))
        elif isinstance(node, ast.ImportFrom):
            yield from (node.module or "").split(".")
            yield from (alias.name for alias in node.names)


def _settings(root: Path) -> dict[str, Any]:
    data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    found: dict[str, Any] = data["tool"]["importlinter"]
    return found


# --- ce que chaque contrôle refuse ------------------------------------------------------------------------------------


def holders(root: Path) -> set[str]:
    """Tout dossier de ``src/traderia`` qui contient du Python, avec ou sans ``__init__.py``."""
    return {f"traderia.{p.name}" for p in _package(root).iterdir() if p.is_dir() and _sources(p)}


def contract_faults(root: Path) -> list[str]:
    settings = _settings(root)
    faults = []
    if {key: value for key, value in settings.items() if key != "contracts"} != {
        "root_package": "traderia",
        "include_external_packages": True,
    }:
        faults.append("réglages généraux")
    mine = [c for c in settings["contracts"] if c.get("name") == NAME]
    if len(mine) != 1:
        return [*faults, "contrat absent ou en double"]
    contract = mine[0]
    if set(contract) != {"name", "type", "source_modules", "forbidden_modules"}:
        faults.append("clé en trop ou en moins")
    if contract.get("type") != "forbidden":
        faults.append("type")
    if sorted(contract.get("forbidden_modules", ())) != sorted(SEND):
        faults.append("modules interdits")
    covered = contract.get("source_modules", ())
    expected = holders(root) - {CONNECTOR}
    faults += [f"paquet oublié : {name}" for name in sorted(expected - set(covered))]
    faults += [f"paquet en trop : {name}" for name in sorted(set(covered) - expected)]
    if len(covered) != len(set(covered)):
        faults.append("paquet en double")
    return faults


def folders_unread(root: Path) -> list[str]:
    package = _package(root)
    return sorted(
        {
            folder.relative_to(package).as_posix()
            for source in _sources(package)
            for folder in (source.parent, *source.parent.parents)
            if folder.is_relative_to(package) and not (folder / "__init__.py").is_file()
        }
    )


def settings_read_first(root: Path) -> list[str]:
    """``import-linter`` lit ``setup.cfg`` et ``.importlinter`` avant ``pyproject.toml`` : une section y suffit à faire
    oublier tous les contrats. Un fichier illisible est refusé aussi."""
    faults = []
    for name in ("setup.cfg", ".importlinter"):
        path = root / name
        if not path.exists():
            continue
        parser = configparser.ConfigParser(interpolation=None)
        try:
            parser.read_string(path.read_text(encoding="utf-8"))
        except (configparser.Error, UnicodeDecodeError):
            faults.append(name)
            continue
        if any(section.split(":")[0].strip() == "importlinter" for section in parser.sections()):
            faults.append(name)
    return faults


def code_at_the_top(root: Path) -> list[str]:
    package = _package(root)
    beside = [p.name for p in package.iterdir() if p.is_file() and p.suffix in {".py", ".pyw", ".pyd", ".so", ".pyc"}]
    faults = sorted(name for name in beside if name != "__init__.py")
    return faults + [f"import, ligne {node.lineno}" for node in _imports(_tree(package / "__init__.py"))]


def imports_of_the_connector_root(root: Path) -> list[int]:
    return [node.lineno for node in _imports(_tree(_package(root) / "mt5" / "__init__.py"))]


def loaded_by_name(root: Path) -> list[str]:
    package = _package(root)
    return [where for p in _sources(package) if _loads(p, where := p.relative_to(package).as_posix())]


def _loads(path: Path, where: str) -> bool:
    text = path.read_text(encoding="utf-8")
    tree = ast.parse(text)
    names, migration = set(_named(tree)), where.startswith(MIGRATIONS)
    if names & BY_NAME:
        return True
    if migration and "mt5" in text.lower():
        return True
    if names & FROM_A_PATH and not migration:
        return True
    return bool(names & PROCESSES or _runs_a_command(tree)) and where not in SUBPROCESSES


def _runs_a_command(tree: ast.Module) -> bool:
    """``os.system`` : le mot seul est trop commun pour être refusé partout."""
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "os" and any(a.name == "system" for a in node.names):
            return True
        if isinstance(node, ast.Attribute) and ast.unparse(node) == "os.system":
            return True
    return False


def outside_the_package(root: Path) -> list[str]:
    faults = [f"src/{p.name}" for p in (root / "src").iterdir() if p.name not in {"traderia", "__pycache__"}]
    faults = [name for name in faults if not name.endswith((".egg-info", ".dist-info"))]
    for folder in ("scripts", "ops", "research"):
        for path in sorted((root / folder).rglob("*")) if (root / folder).is_dir() else []:
            if path.suffix not in {".py", ".pyw", ".ps1", ".psm1", ".sh", ".bat", ".cmd", ".yml", ".yaml", ".toml"}:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if any(name in text for name in ("mt5.adapter", "mt5.official", "mt5/adapter", "mt5/official")) or (
                path.suffix == ".py" and _reaches(path, root / "src")
            ):
                faults.append(path.relative_to(root).as_posix())
    return faults


def _reaches(path: Path, src: Path) -> bool:
    """Un import, relatif ou absolu, de l'adaptateur ou du module officiel. Une chaîne n'en est pas un."""
    here = path.relative_to(src).parent.parts if path.is_relative_to(src) else ()
    for node in _imports(_tree(path)):
        if isinstance(node, ast.Import):
            named = [alias.name for alias in node.names]
        else:
            above = here[: len(here) - node.level + 1] if node.level else ()
            head = ".".join((*above, *(node.module or "").split("."))).strip(".")
            named = [head, *(f"{head}.{alias.name}" for alias in node.names)]
        if any(f"{name}.".startswith(f"{target}.") for name in named for target in SEND):
            return True
    return False


def reaching_the_adapter(root: Path) -> set[str]:
    folder = _package(root) / "mt5"
    return {
        path.relative_to(folder).with_suffix("").as_posix()
        for path in _sources(folder)
        if path.name == "adapter.py" or _reaches(path, root / "src")
    }


def options_of_the_tool(root: Path) -> list[str]:
    """La CI et les crochets lancent l'outil sans option : ``--config`` ou ``--contract`` en écarterait des contrats."""
    files = [root / ".pre-commit-config.yaml", *sorted((root / ".github").rglob("*.yml"))]
    lines = [line.strip() for path in files if path.is_file() for line in path.read_text(encoding="utf-8").splitlines()]
    return [line for line in lines if "lint-imports" in line and not line.endswith("uv run --locked lint-imports")]


def order_mentions(root: Path) -> dict[str, Counter[str]]:
    """Toute mention exacte des deux fonctions du terminal : signature, attribut, variable ou chaîne entière."""
    found: dict[str, Counter[str]] = {}
    for path in _sources(root / "src"):
        count: Counter[str] = Counter()
        for node in ast.walk(_tree(path)):
            name = (
                node.name
                if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.alias)
                else node.attr
                if isinstance(node, ast.Attribute)
                else node.id
                if isinstance(node, ast.Name)
                else node.value
                if isinstance(node, ast.Constant) and isinstance(node.value, str)
                else ""
            )
            if name in ORDER_CALLS:
                count[name] += 1
        if count:
            found[path.relative_to(_package(root)).as_posix()] = count
    return found


# --- le dépôt ---------------------------------------------------------------------------------------------------------


def test_the_contract_covers_every_package_except_the_connector() -> None:
    assert contract_faults(ROOT) == []


def test_every_folder_of_the_package_is_read_by_the_tool() -> None:
    assert folders_unread(ROOT) == []


def test_no_other_file_carries_the_settings_of_the_tool() -> None:
    assert settings_read_first(ROOT) == []


def test_the_tool_runs_without_any_option() -> None:
    assert options_of_the_tool(ROOT) == []
    assert "lint-imports" in (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")


def test_nothing_runs_at_the_top_of_the_package() -> None:
    assert code_at_the_top(ROOT) == []


def test_the_connector_root_imports_nothing() -> None:
    assert imports_of_the_connector_root(ROOT) == []


def test_nothing_is_loaded_by_its_name_and_no_new_process_starts() -> None:
    assert loaded_by_name(ROOT) == []


def test_no_code_outside_the_package_names_the_adapter() -> None:
    assert outside_the_package(ROOT) == []


def test_only_known_modules_of_the_connector_reach_the_adapter() -> None:
    assert reaching_the_adapter(ROOT) <= REACH_THE_ADAPTER


def test_the_two_order_functions_are_named_in_the_adapter_and_nowhere_else() -> None:
    assert order_mentions(ROOT) == {"mt5/adapter.py": Counter(ORDER_CALLS)}


# --- les témoins : chaque contrôle refuse ce qu'il doit refuser -------------------------------------------------------

CONTRACT: Final = f"""\
[tool.importlinter]
root_package = "traderia"
include_external_packages = true

[[tool.importlinter.contracts]]
name = "{NAME}"
type = "forbidden"
source_modules = ["traderia.core", "traderia.runtime"]
forbidden_modules = ["traderia.mt5.adapter", "traderia.mt5.official"]
"""


@pytest.fixture
def copy(tmp_path: Path) -> Path:
    """Un dépôt factice que tous les contrôles acceptent."""
    for name in ("", "core", "runtime", "mt5"):
        put(tmp_path, f"src/traderia/{name}/__init__.py", '"""Paquet."""\n')
    put(
        tmp_path,
        "src/traderia/mt5/adapter.py",
        "class Module:\n"
        "    def order_send(self): ...\n"
        "    def order_check(self): ...\n"
        "def go(mt5, fail):\n"
        '    mt5.order_send(); fail("order_send"); mt5.order_check(); fail("order_check")\n',
    )
    put(tmp_path, "src/traderia/mt5/official.py", "import importlib.metadata\n")
    put(tmp_path, "src/traderia/mt5/service.py", "from .adapter import Module\n")
    put(tmp_path, "src/traderia/storage/__init__.py", "")
    put(tmp_path, "pyproject.toml", CONTRACT.replace('"traderia.runtime"]', '"traderia.runtime", "traderia.storage"]'))
    (tmp_path / "scripts").mkdir()
    return tmp_path


def put(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


CHECKS: Final[tuple[Callable[[Path], object], ...]] = (
    contract_faults,
    folders_unread,
    settings_read_first,
    code_at_the_top,
    imports_of_the_connector_root,
    loaded_by_name,
    outside_the_package,
    options_of_the_tool,
)


def test_the_copy_is_accepted_before_any_witness(copy: Path) -> None:
    assert [check(copy) for check in CHECKS] == [[] for _ in CHECKS]
    assert reaching_the_adapter(copy) == {"adapter", "service"}
    assert order_mentions(copy) == {"mt5/adapter.py": Counter({"order_send": 3, "order_check": 3})}


@pytest.mark.parametrize("name", ["neuf/__init__.py", "neuf/module.py", "neuf/sous/module.py"])
def test_a_new_package_missing_from_the_list_is_refused(copy: Path, name: str) -> None:
    put(copy, f"src/traderia/{name}", "VALUE = None\n")
    assert contract_faults(copy) == ["paquet oublié : traderia.neuf"]


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ('type = "forbidden"', 'type = "independence"'),
        ('"traderia.mt5.adapter", ', ""),
        ('"traderia.core", ', ""),
        ('"traderia.core", ', '"traderia.core", "traderia.core", '),
        ('"traderia.core", ', '"traderia.core", "traderia.mt5", '),
        ("forbidden_modules", 'ignore_imports = ["traderia.core -> traderia.mt5.adapter"]\nforbidden_modules'),
        ("forbidden_modules", "allow_indirect_imports = true\nforbidden_modules"),
        ("include_external_packages = true", "include_external_packages = true\nexclude_type_checking_imports = true"),
        ('root_package = "traderia"', 'root_package = "traderia.core"'),
        ("(ADR 0058)", ""),
    ],
)
def test_a_weaker_contract_is_refused(copy: Path, before: str, after: str) -> None:
    path = copy / "pyproject.toml"
    text = path.read_text(encoding="utf-8")
    assert before in text
    put(copy, "pyproject.toml", text.replace(before, after, 1))
    assert contract_faults(copy) != []


@pytest.mark.parametrize("name", ["core/sous/module.py", "core/sous/plus/module.py"])
def test_a_folder_the_tool_does_not_read_is_refused(copy: Path, name: str) -> None:
    put(copy, f"src/traderia/{name}", "import traderia.mt5.adapter\n")
    assert folders_unread(copy)[0] == "core/sous"


@pytest.mark.parametrize("name", ["setup.cfg", ".importlinter"])
@pytest.mark.parametrize("text", ["[importlinter]\nroot_package = a\n", "[importlinter:contract:1]\n", "abîmé\n"])
def test_settings_read_before_pyproject_are_refused(copy: Path, name: str, text: str) -> None:
    put(copy, name, text)
    assert settings_read_first(copy) == [name]


def test_a_setup_file_without_these_settings_is_accepted(copy: Path) -> None:
    put(copy, "setup.cfg", "[metadata]\nname = traderia\n")
    assert settings_read_first(copy) == []


def test_an_option_given_to_the_tool_is_refused(copy: Path) -> None:
    put(copy, ".github/workflows/ci.yml", "      - run: uv run --locked lint-imports\n")
    assert options_of_the_tool(copy) == []
    put(copy, ".github/workflows/ci.yml", "      - run: uv run --locked lint-imports --config autre.toml\n")
    assert len(options_of_the_tool(copy)) == 1


@pytest.mark.parametrize(
    ("name", "text"),
    [("__init__.py", "from traderia.mt5 import adapter\n"), ("raccourci.py", ""), ("raccourci.pyd", "")],
)
def test_code_at_the_top_of_the_package_is_refused(copy: Path, name: str, text: str) -> None:
    put(copy, f"src/traderia/{name}", text)
    assert len(code_at_the_top(copy)) == 1


def test_an_import_at_the_root_of_the_connector_is_refused(copy: Path) -> None:
    put(copy, "src/traderia/mt5/__init__.py", "def later():\n    from .adapter import Module\n")
    assert imports_of_the_connector_root(copy) == [2]


@pytest.mark.parametrize(
    "text",
    [
        "from importlib import import_module\n",
        "import importlib\nimportlib.import_module('traderia.mt5.adapter')\n",
        "__import__('traderia.mt5.adapter')\n",
        "import runpy\n",
        "exec('import traderia.mt5.adapter')\n",
        "eval('1')\n",
        "from importlib.util import spec_from_file_location\n",
        "from importlib.machinery import SourceFileLoader\n",
        "import subprocess\n",
        "import multiprocessing.pool\n",
        "from concurrent.futures import ProcessPoolExecutor\n",
        "import asyncio\nasyncio.create_subprocess_exec('python')\n",
        "import os\nos.system('python')\n",
        "from os import system\n",
        "import os\nos.execv('python', [])\n",
        "import os\nos.startfile('python')\n",
    ],
)
def test_a_module_loaded_by_name_or_another_process_is_refused(copy: Path, text: str) -> None:
    put(copy, "src/traderia/core/module.py", text)
    assert loaded_by_name(copy) == ["core/module.py"]


@pytest.mark.parametrize("name", sorted(SUBPROCESSES))
def test_the_known_processes_are_accepted_but_load_nothing_by_name(copy: Path, name: str) -> None:
    put(copy, f"src/traderia/{name}", "import subprocess\n")
    assert loaded_by_name(copy) == []
    put(copy, f"src/traderia/{name}", "import subprocess\nimport runpy\n")
    assert loaded_by_name(copy) == [name]


def test_a_migration_reads_the_previous_one_but_never_the_connector(copy: Path) -> None:
    name = f"{MIGRATIONS}versions/0099_essai.py"
    text = "import importlib.util\nimportlib.util.spec_from_file_location('precedente', 'chemin')\n"
    put(copy, f"src/traderia/{name}", text)
    assert loaded_by_name(copy) == []
    put(copy, f"src/traderia/{name}", text + "PATH = 'MT5/adapter.py'\n")
    assert loaded_by_name(copy) == [name]
    put(copy, f"src/traderia/{name}", "__import__('os')\n")
    assert loaded_by_name(copy) == [name]


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("src/autre/module.py", ""),
        ("src/module.py", ""),
        ("scripts/envoi.py", "from traderia.mt5.adapter import Mt5Broker\n"),
        ("scripts/envoi.py", "from traderia.mt5 import adapter\n"),
        ("scripts/envoi.py", "import traderia.mt5.official\n"),
        ("ops/windows/envoi.ps1", "python -m traderia.mt5.adapter\n"),
        ("research/essai/envoi.py", "PATH = 'src/traderia/mt5/adapter.py'\n"),
    ],
)
def test_code_outside_the_package_naming_the_adapter_is_refused(copy: Path, name: str, text: str) -> None:
    put(copy, name, text)
    assert len(outside_the_package(copy)) == 1


@pytest.mark.parametrize(
    "text",
    [
        "from .adapter import Module\n",
        "from . import adapter\n",
        "from .official import load\n",
        "from ..mt5.adapter import Module\n",
        "from .. import mt5\nfrom ..mt5 import official\n",
        "from traderia.mt5.adapter import Module\n",
        "from traderia.mt5 import official\n",
        "import traderia.mt5.adapter\n",
        "def later():\n    from .adapter import Module\n",
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from .adapter import Module\n",
    ],
)
def test_a_new_module_of_the_connector_reaching_the_adapter_is_seen(copy: Path, text: str) -> None:
    put(copy, "src/traderia/mt5/neuf.py", text)
    assert reaching_the_adapter(copy) - REACH_THE_ADAPTER == {"neuf"}


def test_a_module_in_a_subfolder_of_the_connector_is_seen(copy: Path) -> None:
    put(copy, "src/traderia/mt5/sous/__init__.py", "")
    put(copy, "src/traderia/mt5/sous/neuf.py", "from ..adapter import Module\n")
    put(copy, "src/traderia/mt5/sous/voisin.py", "from .adapter import Other\n")
    assert reaching_the_adapter(copy) - REACH_THE_ADAPTER == {"sous/neuf"}


def test_a_module_whose_name_only_looks_like_the_adapter_is_not_seen(copy: Path) -> None:
    put(copy, "src/traderia/mt5/neuf.py", "from .adapters_list import NAMES\nfrom ..sources.adapter import Item\n")
    assert reaching_the_adapter(copy) == {"adapter", "service"}


@pytest.mark.parametrize(
    "text",
    [
        "def go(mt5):\n    mt5.order_send()\n",
        "def go(mt5):\n    return mt5.order_check\n",
        "def go(mt5):\n    getattr(mt5, 'order_send')()\n",
        "from MetaTrader5 import order_send\n",
        "def order_send(): ...\n",
    ],
)
def test_any_other_mention_of_the_two_order_functions_is_seen(copy: Path, text: str) -> None:
    put(copy, "src/traderia/mt5/neuf.py", text)
    assert "mt5/neuf.py" in order_mentions(copy)
    put(copy, "src/traderia/mt5/neuf.py", "")
    put(copy, "src/traderia/mt5/adapter.py", (copy / "src/traderia/mt5/adapter.py").read_text(encoding="utf-8") + text)
    assert order_mentions(copy) != {"mt5/adapter.py": Counter(ORDER_CALLS)}


def test_a_sentence_about_the_two_functions_is_not_a_mention(copy: Path) -> None:
    put(copy, "src/traderia/mt5/neuf.py", '"""Rien ici n\'appelle ``order_send`` ni ``order_check``."""\n')
    assert "mt5/neuf.py" not in order_mentions(copy)
