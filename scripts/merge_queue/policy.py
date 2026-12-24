"""Règles pures : fichiers sensibles, contrôles obligatoires, protections de ``main``."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final

# Fusion par le propriétaire seul : dans ce projet, fusionner une ADR vaut adoption de son texte. Les fichiers qui
# définissent les contrôles, la file elle-même et les règles de travail en font partie.
OWNER_ONLY: Final[Mapping[str, tuple[str, ...]]] = {
    "adr": ("docs/adr/",),
    "contrats": ("src/traderia/core/contracts/", "schemas/", "docs/contracts/"),
    "migrations": ("migrations/", "src/traderia/storage/db/migrations/"),
    "regles": ("CLAUDE.md", "docs/DEV_RULES.md", ".gitattributes", ".gitleaks.toml", ".pre-commit-config.yaml"),
    "file": (".github/", "ops/github/", "scripts/merge_queue/", "tests/unit/test_merge_queue"),
}
# Fusion par la file, à condition que la ligne approuvée nomme chaque catégorie touchée.
SENSITIVE: Final[Mapping[str, tuple[str, ...]]] = {
    "control": ("src/traderia/control/", "src/traderia/control_service", "src/traderia/runtime/"),
    "mt5": ("src/traderia/mt5/", "mql5/"),
    "vault": ("src/traderia/vault/",),
    "config": ("config/", "src/traderia/config/"),
    "storage": ("src/traderia/storage/",),
    "ops": ("ops/", "scripts/"),
    "dependances": ("pyproject.toml", "uv.lock", "ui/package.json", "ui/package-lock.json", "ui/.npmrc"),
}
EXISTING_TESTS: Final = "essais"


@dataclass(frozen=True, slots=True)
class Change:
    """Un fichier changé, sans suivi des renommages : un déplacement compte une suppression et un ajout."""

    status: str
    path: str


def _touched(changes: Iterable[Change], areas: Mapping[str, tuple[str, ...]]) -> frozenset[str]:
    paths = [change.path for change in changes]
    return frozenset(name for name, prefixes in areas.items() if any(path.startswith(prefixes) for path in paths))


def _is_test(path: str) -> bool:
    interface = path.startswith("ui/") and any(mark in path for mark in (".test.", "/test/", "/tests/"))
    return interface or path.startswith("tests/")


def owner_only_areas(changes: Sequence[Change]) -> frozenset[str]:
    return _touched(changes, OWNER_ONLY)


def required_labels(changes: Sequence[Change]) -> frozenset[str]:
    labels = _touched(changes, SENSITIVE)
    if any(change.status != "A" and _is_test(change.path) for change in changes):
        labels |= {EXISTING_TESTS}
    return labels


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


class Checks(StrEnum):
    GREEN = "green"
    PENDING = "pending"
    MISSING = "missing"
    RED = "red"


def evaluate_checks(required: Iterable[RequiredCheck], runs: Sequence[CheckRun]) -> tuple[Checks, tuple[str, ...]]:
    """État des contrôles exigés. Seul ``success`` compte : un contrôle ignoré ou neutre n'est pas une réussite."""
    states: dict[Checks, list[str]] = {state: [] for state in Checks}
    for check in sorted(required):
        same = [run for run in runs if (run.name, run.app_id) == (check.name, check.app_id)]
        latest = max(same, key=lambda run: run.id, default=None)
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
