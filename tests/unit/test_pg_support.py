"""Accès des tests au PostgreSQL du poste : demande explicite seulement, jamais un coffre ouvert par défaut ; un
serveur exigé ou demandé mais absent est un échec, jamais un test ignoré (décision du propriétaire du 2026-12-12)."""

from __future__ import annotations

import inspect
from collections.abc import Callable

import pytest

from tests import pg_support
from traderia.storage.db.settings import DatabaseSecretMissingError

pytestmark = pytest.mark.unit

MODES = ("TRADERIA_TEST_PG_TRUST", "TRADERIA_TEST_PG_REQUIRED", pg_support.LOCAL_OPT_IN)


class EmptyStore:
    def exists(self, name: str) -> bool:
        return False


@pytest.fixture
def vault(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Ouvertures du coffre, qui est toujours vide ici ; aucune variable de mode au départ."""
    opened: list[str] = []

    def open_store(kind: str, _directory: object) -> tuple[str, EmptyStore]:
        opened.append(kind)
        return "memory", EmptyStore()

    monkeypatch.setattr("traderia.vault.open_secret_store", open_store)
    for name in MODES:
        monkeypatch.delenv(name, raising=False)
    return opened


def start_fixture() -> None:
    """Déroule la fixture ``pg_db`` jusqu'à sa première décision, sans base."""
    fixture: Callable[[], object] = inspect.unwrap(pg_support.pg_db.__wrapped__)  # type: ignore[attr-defined]
    next(fixture())  # type: ignore[call-overload]


@pytest.mark.parametrize("value", [None, "", "0", "true", "yes"])
def test_without_the_exact_opt_in_the_vault_stays_closed_and_tests_are_skipped(
    vault: list[str], monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    if value is not None:
        monkeypatch.setenv(pg_support.LOCAL_OPT_IN, value)
    with pytest.raises(pytest.skip.Exception, match=pg_support.LOCAL_OPT_IN):
        start_fixture()
    pg_support.claim_server()
    assert vault == []


def test_required_alone_fails_and_never_falls_back_to_the_local_server(
    vault: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TRADERIA_TEST_PG_REQUIRED", "1")
    with pytest.raises(pytest.fail.Exception, match="sans serveur désigné"):
        start_fixture()
    assert vault == []


def test_the_opt_in_reads_the_vault_and_a_missing_secret_is_an_error(
    vault: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(pg_support.LOCAL_OPT_IN, "1")
    with pytest.raises(DatabaseSecretMissingError, match="absent du coffre"):
        start_fixture()
    assert vault == ["auto"]


def test_the_passwordless_mode_of_the_ci_never_opens_the_vault(
    vault: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in MODES:
        monkeypatch.setenv(name, "1")
    admin = pg_support._admin()
    assert admin is not None and admin[1] is None
    assert vault == []
