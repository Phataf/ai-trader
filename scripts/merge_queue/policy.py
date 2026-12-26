"""Règles pures : fichiers réservés ou à nommer, contrôles obligatoires, protections de ``main``."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, Final

# Fusion par le propriétaire seul. Dans ce projet, fusionner une ADR vaut adoption de son texte ; de même, les limites,
# les règles de travail et tout ce qui définit les contrôles ne changent que de sa main.
OWNER_PATHS: Final[Mapping[str, tuple[str, ...]]] = {
    "adr": ("docs/adr/",),
    "contrats": ("src/traderia/core/contracts/", "schemas/", "docs/contracts/"),
    "migrations": ("migrations/", "src/traderia/storage/db/migrations/"),
    "limites": ("config/compliance.yaml", "config/control/", "config/keys/", "config/real/"),
    "regles": (
        "docs/ACCEPTANCE.md",
        "docs/DEV_RULES.md",
        "docs/chantiers/COORDINATION.md",
        "docs/chantiers/README.md",
        "docs/runbook/protection-branche-main.md",
        "prompts/",
    ),
    "controles": (".github/", "ops/github/", "scripts/check_branch_coverage.py", "ui/scripts/"),
    "file": (
        "docs/runbook/file-de-fusion.md",
        "scripts/merge_queue/",
        "tests/merge_queue_support.py",
        "tests/unit/test_merge_queue",
    ),
}
# Zones réservées que la liste peut adopter, PR par PR, en les nommant (« adopte »). Les autres, jamais.
ADOPTABLE: Final = frozenset({"adr", "contrats", "migrations"})
# Réservés où qu'ils soient : un nouveau fichier de ce nom suffit à changer ou à taire un contrôle.
OWNER_NAMES: Final[Mapping[str, frozenset[str]]] = {
    "regles": frozenset({".claude", "claude.md"}),
    "controles": frozenset(
        {
            ".coveragerc",
            ".gitattributes",
            ".gitleaks.toml",
            ".gitleaksignore",
            ".importlinter",
            ".mypy.ini",
            ".npmrc",
            ".pre-commit-config.yaml",
            ".pytest.ini",
            ".pytest.toml",
            ".ruff.toml",
            "biome.json",
            "biome.jsonc",
            "conftest.py",
            "mypy.ini",
            "pyproject.toml",
            "pytest.ini",
            "pytest.toml",
            "ruff.toml",
            "setup.cfg",
            "tox.ini",
            "uv.toml",
        }
    ),
}
# Les outils lisent leurs réglages à la racine du dépôt et de ui/ : tout autre fichier y est réservé.
TOOL_ROOTS: Final = frozenset({"", "ui"})
DEPENDENCIES: Final = frozenset({"uv.lock", "ui/package-lock.json"})
DOCUMENTS: Final = frozenset({"CHANGELOG.md", "README.md", "ui/README.md"})
ORDINARY_AT_ROOT: Final = DEPENDENCIES | DOCUMENTS | {"ui/index.html"}
PACKAGE: Final = "src/traderia/"
EXISTING_TESTS: Final = "essais"


@dataclass(frozen=True, slots=True)
class Change:
    """Un fichier changé, sans suivi des renommages : un déplacement compte une suppression et un ajout."""

    status: str
    path: str


def _owner_only_area(path: str) -> str | None:
    # Windows ne distingue pas les majuscules : « Conftest.py » y vaut « conftest.py ».
    folded = path.casefold()
    for area, prefixes in OWNER_PATHS.items():
        if folded.startswith(tuple(prefix.casefold() for prefix in prefixes)):
            return area
    for area, names in OWNER_NAMES.items():
        if not names.isdisjoint(folded.split("/")):
            return area
    at_root = path.rpartition("/")[0] in TOOL_ROOTS
    return "controles" if at_root and path not in ORDINARY_AT_ROOT else None


def _is_test(path: str) -> bool:
    interface = path.startswith("ui/") and any(mark in path for mark in (".test.", "/test/", "/tests/"))
    return interface or path.startswith("tests/")


def _label(change: Change) -> str | None:
    """Nom à écrire dans la liste. Tout chemin en a un, sauf la documentation et les essais neufs."""
    path = change.path
    if path.startswith("docs/") or path in DOCUMENTS:
        return None
    if path in DEPENDENCIES:
        return "dependances"
    if _is_test(path):
        return None if change.status == "A" else EXISTING_TESTS
    # Le nom du paquet ou du dossier : un dossier créé demain est à nommer sans que personne ait à y penser ici.
    inside = path.removeprefix(PACKAGE)
    return inside.partition("/")[0].removesuffix(".py")


def owner_only_areas(changes: Iterable[Change]) -> frozenset[str]:
    return frozenset(area for change in changes if (area := _owner_only_area(change.path)))


def required_labels(changes: Iterable[Change]) -> frozenset[str]:
    """Catégories à nommer, hors fichiers réservés : le propriétaire voit ceux-là en fusionnant lui-même."""
    ordinary = (change for change in changes if _owner_only_area(change.path) is None)
    return frozenset(label for change in ordinary if (label := _label(change)))


@dataclass(frozen=True, slots=True, order=True)
class RequiredCheck:
    name: str
    app_id: int


@dataclass(frozen=True, slots=True)
class CheckRun:
    id: int
    name: str
    app_id: int
    status: str
    conclusion: str | None
    started_at: datetime | None = None


class Checks(StrEnum):
    GREEN = "green"
    PENDING = "pending"
    MISSING = "missing"
    RED = "red"


def _latest(check: RequiredCheck, runs: Sequence[CheckRun]) -> CheckRun | None:
    same = [run for run in runs if (run.name, run.app_id) == (check.name, check.app_id)]
    return max(same, key=lambda run: run.id, default=None)


def red_runs(required: Iterable[RequiredCheck], runs: Sequence[CheckRun]) -> tuple[CheckRun, ...]:
    latest = [run for check in sorted(required) if (run := _latest(check, runs))]
    return tuple(run for run in latest if run.status == "completed" and run.conclusion != "success")


# Étapes de ``ci.yml`` antérieures à tout code du projet, comme le téléchargement de l'image PostgreSQL : leur échec ne
# dit rien de la PR. Tout autre échec est un vrai échec, jamais relancé.
PREPARATION: Final = frozenset({"Set up job", "Initialize containers", "PostgreSQL de test (Linux)"})
MAX_ATTEMPTS: Final = 3


@dataclass(frozen=True, slots=True)
class Failure:
    """Contrôle rouge lancé par GitHub Actions : son exécution et les étapes en échec."""

    run: int
    attempt: int
    finished: bool
    steps: frozenset[str]

    @property
    def is_preparation(self) -> bool:
        return bool(self.steps) and self.steps <= PREPARATION and self.attempt < MAX_ATTEMPTS


def broken_preparation(red: Iterable[CheckRun], failure_of: Callable[[CheckRun], Failure]) -> frozenset[int] | None:
    """Exécutions à relancer si tous les contrôles rouges ont échoué avant le code du projet, sinon ``None``.

    Une exécution pas encore terminée n'y figure pas : GitHub ne relance que ce qui est fini.
    """
    relaunch: set[int] = set()
    for run in red:
        failure = failure_of(run) if run.conclusion == "failure" else None
        if failure is None or not failure.is_preparation:
            return None
        if failure.finished:
            relaunch.add(failure.run)
    return frozenset(relaunch)


def evaluate_checks(required: Iterable[RequiredCheck], runs: Sequence[CheckRun]) -> tuple[Checks, tuple[str, ...]]:
    """État des contrôles exigés. Seul ``success`` compte : un contrôle ignoré ou neutre n'est pas une réussite."""
    states: dict[Checks, list[str]] = {state: [] for state in Checks}
    for check in sorted(required):
        latest = _latest(check, runs)
        if latest is None:
            states[Checks.MISSING].append(check.name)
        elif latest.status != "completed":
            states[Checks.PENDING].append(check.name)
        else:
            states[Checks.GREEN if latest.conclusion == "success" else Checks.RED].append(check.name)
    for state in (Checks.RED, Checks.MISSING, Checks.PENDING):
        if states[state]:
            return state, tuple(states[state])
    # Une liste de contrôles vide n'est jamais verte : elle dirait que main n'exige plus rien.
    return (Checks.GREEN if states[Checks.GREEN] else Checks.MISSING), tuple(states[Checks.GREEN])


Rule = Mapping[str, Any]


def _parameters(rules: Sequence[Rule], kind: str) -> list[Mapping[str, Any]]:
    return [rule.get("parameters") or {} for rule in rules if rule.get("type") == kind]


def required_checks(rules: Sequence[Rule]) -> frozenset[RequiredCheck]:
    return frozenset(
        RequiredCheck(str(check["context"]), int(check.get("integration_id") or 0))
        for parameters in _parameters(rules, "required_status_checks")
        for check in parameters.get("required_status_checks", ())
    )


def _as_strict(live: Any, expected: Any) -> bool:
    if isinstance(expected, bool):
        # Seul un verrou activé dans la référence est exigé ; en activer un de plus n'affaiblit rien.
        return live is True or not expected
    return isinstance(live, int) and live >= expected if isinstance(expected, int) else True


def protection_gaps(live: Sequence[Rule], expected: Sequence[Rule]) -> tuple[str, ...]:
    """Ce qui manque à ``main`` par rapport à la référence du dépôt (``ops/github/ruleset-main.json``)."""
    gaps = [f"contrôle {check.name}" for check in sorted(required_checks(expected) - required_checks(live))]
    for rule in expected:
        kind = str(rule["type"])
        candidates = _parameters(live, kind)
        if not candidates:
            gaps.append(f"règle {kind}")
            continue
        for name, value in (rule.get("parameters") or {}).items():
            # do_not_enforce_on_create ne vise que la création d'une branche.
            if name in {"do_not_enforce_on_create", "required_status_checks"}:
                continue
            if not any(_as_strict(candidate.get(name), value) for candidate in candidates):
                gaps.append(f"réglage {name}")
    return tuple(gaps)
