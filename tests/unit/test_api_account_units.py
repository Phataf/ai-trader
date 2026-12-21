"""Vue multicompte en lecture seule (option O1 de l'étude multicomptes v2) : tests rouges, écrits avant le code.

Route ``GET /api/v1/account-units`` : une ligne par unité, dans l'ordre A, B, C, R, Labo, puis une ligne réelle
générique. La liste vient de constantes du code : un changement de liste passe par une PR relue, jamais par un
réglage local. Le module ``traderia.api.account_units`` ne lit aucun fichier ; la facette « Déclaration » se remplit
à l'écran, par rapprochement avec ``/accounts`` (testée avec l'écran).

Correspondance avec les critères :

- O1-a : verrou de code faux, la ligne réelle est verrouillée, motif 1 « s'applique », motifs 2 à 8 « non évalués » ;
  la réponse suit la constante ``traderia.core.safety.REAL_TRADING_AVAILABLE``, sans copie locale ;
- O1-b : aucun numéro de compte ni serveur dans la réponse ; seuls les noms logiques ;
- O1-c : aucun montant (budget consommé nul), aucune somme ; toute chaîne appartient à un vocabulaire fermé ;
- O1-d : ``GET`` seul ; ``HEAD`` et ``OPTIONS`` n'en disent pas plus ; ni ``traderia.mt5``, ni ``traderia.vault``, ni
  ``MetaTrader5`` chargés dans un interpréteur neuf qui construit l'application et sert la route ;
- O1-f : champs figés à chaque niveau, aucun champ de mot de passe ni de coffre ;
- O1-g : R et Labo hors de la vue des performances ; aucun mandat « actif » ;
- O1-h : liste blanche des imports du module, fonctions comprises ; aucun nom d'ouverture, d'évaluation ou
  d'environnement dans son arbre syntaxique ;
- O1-i : la liste exacte, dans l'ordre.

O1-e (aucun formulaire à l'écran) et les trois états de la facette « Déclaration » sont testés avec l'écran. La ligne
réelle ne cite aucune procédure de déverrouillage (règle 7). Références synthétiques, aucune connexion, aucune base.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.unit.test_api_app import FORBIDDEN_TEXT, client
from traderia.api.app import API_PREFIX
from traderia.api.schemas import ResponseMeta
from traderia.core import safety

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
MODULE = "traderia.api.account_units"
MODULE_FILE = ROOT / "src" / "traderia" / "api" / "account_units.py"
ROUTE = f"{API_PREFIX}/account-units"

EXPECTED_REFS = ["xm-demo-a", "xm-demo-b", "xm-demo-c", "xm-demo-r", "xm-demo-lab", None]
EXPECTED_ROLES = ["COMPARISON_A", "COMPARISON_B", "COMPARISON_C", "ACCEPTANCE", "RESEARCH", "REAL"]
BODY_FIELDS = {"meta", "units", "note"}
UNIT_FIELDS = {
    "account_ref",
    "role",
    "in_performance_view",
    "observation",
    "qualification",
    "mandate_state",
    "real_lock",
    "budget_consumed",
}
LOCK_FIELDS = {"locked", "motives"}
MOTIVE_FIELDS = {"motive", "state"}
CRITERION_FIELDS = {"criterion", "state"}
REAL_MOTIVES = [
    "CODE_LOCK",
    "REAL_CONFIG",
    "REAL_DOCUMENT",
    "ACCOUNT_PASSWORD",
    "INSTANCE_MODE",
    "REAL_MANDATE",
    "GLOBAL_LOSS_BUDGET",
    "STATISTICAL_GATE",
]
QUALIFICATION = [f"Q{n}" for n in range(1, 8)]
OBSERVATION_STATES = {"OBSERVED", "INTERRUPTED", "LATE", "NONE", "NOT_DEPLOYED"}
NOTE = "La qualification n'est pas exigée par le contrôle aujourd'hui ; elle est affichée, pas appliquée."
VOCABULARY = frozenset(
    {
        *(ref for ref in EXPECTED_REFS if ref is not None),
        *EXPECTED_ROLES,
        *REAL_MOTIVES,
        *QUALIFICATION,
        *OBSERVATION_STATES,
        "UNKNOWN",
        "NOT_EVALUATED",
        "APPLIES",
        NOTE,
    }
)

# Liste blanche des imports du module, où qu'ils soient (fonctions comprises). Toute autre source est refusée.
ALLOWED_IMPORTS = frozenset({"__future__", "typing", "enum", "traderia.core.safety", "traderia.api.schemas"})
NEVER_ALLOWED = ("os", "os.path", "pathlib", "yaml", "io", "shutil", "glob", "sqlite3")
FORBIDDEN_NAMES = frozenset(
    {"open", "exec", "eval", "compile", "__import__", "getattr", "globals", "environ", "getenv"}
)


def _body() -> dict[str, Any]:
    response = client().get(ROUTE)
    assert response.status_code == 200, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


def _units() -> list[dict[str, Any]]:
    units = _body()["units"]
    assert isinstance(units, list)
    return units


def _scanned() -> dict[str, Any]:
    """Ce que balaient le vocabulaire fermé, les nombres et la règle 7 : ``units`` et ``note``, jamais ``meta``
    (``generated_at`` porte des chiffres)."""
    body = _body()
    return {"units": body["units"], "note": body["note"]}


def _values(node: Any) -> list[Any]:
    if isinstance(node, dict):
        return [v for value in node.values() for v in _values(value)]
    if isinstance(node, list):
        return [v for value in node for v in _values(value)]
    return [node]


def _keys(node: Any) -> list[str]:
    if isinstance(node, dict):
        return [*node.keys(), *(k for value in node.values() for k in _keys(value))]
    if isinstance(node, list):
        return [k for value in node for k in _keys(value)]
    return []


def _module_tree() -> ast.Module:
    return ast.parse(MODULE_FILE.read_text(encoding="utf-8"), filename=str(MODULE_FILE))


def _imported_modules(tree: ast.AST) -> list[str]:
    """Modules importés, où qu'ils soient : ``from traderia.core import safety`` donne ``traderia.core.safety``."""
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                found.append("." * node.level + (node.module or ""))
            elif node.module in {"traderia", "traderia.core", "traderia.api"}:
                found.extend(f"{node.module}.{alias.name}" for alias in node.names)
            else:
                found.append(node.module or "")
    return found


# --- O1-i : la liste exacte, dans l'ordre ------------------------------------------------------------------------


def test_the_units_are_exactly_a_b_c_r_lab_and_one_real_line_in_this_order() -> None:
    units = _units()
    assert [unit["account_ref"] for unit in units] == EXPECTED_REFS
    assert [unit["role"] for unit in units] == EXPECTED_ROLES


def test_the_response_carries_the_fixed_qualification_note() -> None:
    assert _body()["note"] == NOTE


# --- O1-f et R3 : champs figés, vocabulaire fermé -------------------------------------------------------------------


def test_the_body_and_every_unit_have_exactly_the_fixed_fields() -> None:
    body = _body()
    assert set(body) == BODY_FIELDS
    assert ResponseMeta.model_validate(body["meta"]).read_only is True
    for unit in body["units"]:
        assert set(unit) == UNIT_FIELDS, unit.get("account_ref")
        assert all(set(item) == CRITERION_FIELDS for item in unit["qualification"])
        if unit["real_lock"] is not None:
            assert set(unit["real_lock"]) == LOCK_FIELDS
            assert all(set(motive) == MOTIVE_FIELDS for motive in unit["real_lock"]["motives"])


def test_every_string_value_belongs_to_the_closed_vocabulary() -> None:
    strings = [value for value in _values(_scanned()) if isinstance(value, str)]
    assert strings
    assert [value for value in strings if value not in VOCABULARY] == []


def test_no_key_names_a_password_a_vault_a_login_or_a_server() -> None:
    for key in _keys(_body()):
        assert not re.search(r"password|secret|vault|coffre|login|server|serveur|path|chemin", key, re.IGNORECASE), key


# --- O1-a et R5 : la ligne réelle -----------------------------------------------------------------------------------


def test_the_real_line_is_locked_by_the_code_lock_and_the_other_motives_are_not_evaluated() -> None:
    assert safety.REAL_TRADING_AVAILABLE is False  # précondition : verrou de code en place (ADR 0026)
    real = _units()[-1]
    assert real["account_ref"] is None
    lock = real["real_lock"]
    assert lock["locked"] is True
    assert [motive["motive"] for motive in lock["motives"]] == REAL_MOTIVES
    assert lock["motives"][0]["state"] == "APPLIES"
    assert [motive["state"] for motive in lock["motives"][1:]] == ["NOT_EVALUATED"] * 7


def test_the_code_lock_motive_follows_the_safety_constant_without_a_local_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    """Preuve du lien avec la constante seulement : ce test n'affirme jamais un état déverrouillé attendu."""
    monkeypatch.setattr(safety, "REAL_TRADING_AVAILABLE", True)
    lock = _units()[-1]["real_lock"]
    assert lock["motives"][0] == {"motive": "CODE_LOCK", "state": "NOT_EVALUATED"}
    assert lock["locked"] is True  # les motifs 2 à 8 restent non évalués : rien n'est jamais dit levé


def test_no_motive_is_ever_reported_satisfied_while_the_code_lock_holds() -> None:
    real = _units()[-1]
    assert {motive["state"] for motive in real["real_lock"]["motives"]} <= {"APPLIES", "NOT_EVALUATED"}
    assert "SATISFIED" not in json.dumps(_scanned())


def test_only_the_real_line_carries_a_lock() -> None:
    assert all(unit["real_lock"] is None for unit in _units()[:-1])


def test_the_response_names_no_unlock_procedure() -> None:
    body = json.dumps(_scanned(), ensure_ascii=False).lower()
    words = ("traderia doc", "traderia vault", "traderia_mode", "=real", "doc sign", "vault set", "xm-real-")
    for word in (*words, "déverrouill", "unlock", "procédure"):
        assert word not in body, word


# --- O1-b : aucune identité de compte -------------------------------------------------------------------------------


def test_no_account_number_server_or_secret_reaches_the_response() -> None:
    assert not re.search(r"\d{5,}", json.dumps(_scanned(), ensure_ascii=False))
    text = client().get(ROUTE).text
    for word in FORBIDDEN_TEXT:
        assert word not in text, word


def test_the_only_identifiers_are_logical_names() -> None:
    for unit in _units():
        ref = unit["account_ref"]
        assert ref is None or re.fullmatch(r"xm-demo-[a-z]+", ref), ref


# --- O1-c : aucun montant, aucun zéro pour l'inconnu ----------------------------------------------------------------


def test_budget_consumed_is_never_a_value() -> None:
    assert all(unit["budget_consumed"] is None for unit in _units())


def test_no_unit_carries_a_number() -> None:
    for unit in _units():
        numbers = [v for v in _values(unit) if isinstance(v, int | float) and not isinstance(v, bool)]
        assert numbers == [], unit["account_ref"]


def test_unknown_states_are_named_never_zero_or_false() -> None:
    for unit in _units():
        assert unit["mandate_state"] == "UNKNOWN"
        assert [item["criterion"] for item in unit["qualification"]] == QUALIFICATION
        assert {item["state"] for item in unit["qualification"]} == {"NOT_EVALUATED"}
        assert unit["observation"] in OBSERVATION_STATES


# --- O1-g : R et Labo hors de la vue des performances ---------------------------------------------------------------


def test_only_a_b_and_c_enter_the_performance_view() -> None:
    assert [unit["in_performance_view"] for unit in _units()] == [True, True, True, False, False, False]


def test_no_unit_is_reported_active_for_a_strategy() -> None:
    assert '"ACTIVE"' not in json.dumps(_scanned())


def test_observation_is_not_deployed_without_a_series_setting() -> None:
    assert {unit["observation"] for unit in _units()} == {"NOT_DEPLOYED"}


# --- O1-d et R6 : lecture seule -------------------------------------------------------------------------------------


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
def test_the_route_refuses_every_other_method(method: str) -> None:
    response = client().request(method, ROUTE)
    assert response.status_code == 405
    assert response.json() == {"error": "method_not_allowed"}


def test_head_reveals_nothing_more_than_get() -> None:
    """HEAD n'est servi par aucune route de l'application : 405, corps vide, comme sur une route existante."""
    get = client().get(ROUTE)
    head = client().head(ROUTE)
    existing = client().head(f"{API_PREFIX}/services")
    assert get.status_code == 200
    assert head.status_code == 405
    assert head.content == b""
    assert set(head.headers) <= set(get.headers)
    assert (head.status_code, head.content) == (existing.status_code, existing.content)


_PROCESS_PROBE = r"""
import json
import sys

from tests.unit.test_api_app import client

status = client().get(sys.argv[1]).status_code
watched = ("MetaTrader5", "traderia.mt5", "traderia.vault", "traderia.config.accounts")
loaded = sorted(n for n in sys.modules if any(n == w or n.startswith(w + ".") for w in watched))
print(json.dumps({"status": status, "module": sys.argv[2] in sys.modules, "loaded": loaded}))
"""


def test_serving_the_route_loads_no_connector_vault_or_account_file_reader() -> None:
    """O1-d, dans un interpréteur neuf : application construite, route servie, puis lecture de ``sys.modules``."""
    result = subprocess.run(  # noqa: S603 - interpréteur courant, sonde fixe, aucune entrée extérieure
        [sys.executable, "-c", _PROCESS_PROBE, ROUTE, MODULE], capture_output=True, text=True, check=False, cwd=ROOT
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert json.loads(result.stdout.strip().splitlines()[-1]) == {"status": 200, "module": True, "loaded": []}


# --- O1-h et R1, R2 : le module ne lit rien -------------------------------------------------------------------------


def test_the_whitelist_never_admits_a_file_or_system_module() -> None:
    assert [name for name in NEVER_ALLOWED if name in ALLOWED_IMPORTS] == []


def test_every_import_of_the_module_is_on_the_whitelist_even_inside_a_function() -> None:
    imported = _imported_modules(_module_tree())
    assert "traderia.core.safety" in imported
    assert [name for name in imported if name not in ALLOWED_IMPORTS] == []


def test_the_module_names_no_file_evaluation_or_environment_access() -> None:
    names = []
    for node in ast.walk(_module_tree()):
        name = node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else None
        if name in FORBIDDEN_NAMES:
            names.append(f"{name} (ligne {getattr(node, 'lineno', '?')})")
    assert names == []
