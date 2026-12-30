"""La vue du registre des documents signés (0012) admet la clé ``qualified_ea_version`` (ADR 0051).

``roles.UI_REGISTRY_KEYS`` ferme la liste des clés qu'un corps de mandat peut porter pour que l'interface le lise ; un
champ de plus dans ``Mandate`` exige une migration qui recrée la vue (``test_ui_grants``). Cette migration ne change
que la vue : ni droit, ni rôle, ni table. Elle porte un numéro provisoire, fixé à l'atterrissage (tête de ``main`` + 1).
La descente rend la liste d'avant, figée dans le fichier, car la 0012 relit ``roles`` à l'import.

Aucune base ici : les essais sur PostgreSQL sont dans ``tests/integration/test_pg_ui_grants.py`` (CI).
"""

from __future__ import annotations

import importlib
from types import ModuleType

import pytest

from traderia.storage.db import roles as r

pytestmark = pytest.mark.unit

MIGRATION = "traderia.storage.db.migrations.versions.0023_ui_registry_qualified_ea_version"
OLD_VIEW = "traderia.storage.db.migrations.versions.0012_ui_least_privilege"
NEW_KEY = "qualified_ea_version"
HEADER = f"CREATE OR REPLACE VIEW tia.{r.UI_REGISTRY_VIEW} WITH (security_barrier = true) AS"


def migration() -> ModuleType:
    return importlib.import_module(MIGRATION)


def test_the_migration_follows_the_head_of_main_under_a_provisional_number() -> None:
    module = migration()
    assert (module.revision, module.down_revision) == ("0023", "0022")


def test_the_new_list_is_the_one_of_roles_with_exactly_one_key_more() -> None:
    module = migration()
    assert module.NEW_KEYS == r.UI_REGISTRY_KEYS
    assert set(module.NEW_KEYS) - set(module.OLD_KEYS) == {NEW_KEY}
    assert set(module.OLD_KEYS) <= set(module.NEW_KEYS)
    assert len(set(module.OLD_KEYS)) == len(module.OLD_KEYS) == 77
    assert list(module.OLD_KEYS) == sorted(module.OLD_KEYS)


def test_the_view_text_carries_the_key_only_in_the_new_list() -> None:
    module = migration()
    new, old = module.registry_view(module.NEW_KEYS), module.registry_view(module.OLD_KEYS)
    assert new.startswith(HEADER)
    assert old.startswith(HEADER)
    assert f"'{NEW_KEY}'" in new
    assert f"'{NEW_KEY}'" not in old


def test_the_replaced_view_is_the_one_a_fresh_base_builds() -> None:
    """Une base neuve passe par la 0012 puis la 0023 : la vue est la même que celle d'une base migrée."""
    module = migration()
    fresh = importlib.import_module(OLD_VIEW).REGISTRY_VIEW
    assert module.registry_view(module.NEW_KEYS).replace("CREATE OR REPLACE VIEW", "CREATE VIEW", 1) == fresh


@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
def test_the_migration_only_replaces_the_view_and_touches_no_right(
    monkeypatch: pytest.MonkeyPatch, direction: str
) -> None:
    module = migration()
    statements: list[str] = []
    monkeypatch.setattr(module.op, "execute", statements.append)
    getattr(module, direction)()
    views = [text for text in statements if text.startswith("CREATE OR REPLACE VIEW")]
    assert len(views) == 1
    others = " ".join(text for text in statements if text not in views).upper()
    for forbidden in ("GRANT", "REVOKE", "DROP", "ALTER", "CREATE", "INSERT", "UPDATE", "DELETE", "TRUNCATE"):
        assert forbidden not in others
    assert (f"'{NEW_KEY}'" in views[0]) is (direction == "upgrade")
