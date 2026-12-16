"""Les outils locaux de sauvegarde ne montrent jamais leur mot de passe (correctif LocalTools, V22).

`LocalTools` porte le mot de passe éventuel du serveur pour le passer à l'environnement du seul processus enfant. Sa
représentation (`repr()` et `str()`), qui peut finir dans une trace, une assertion ou un journal, ne le contient pas.
Le mot de passe reste lisible par l'attribut, pour l'outil qui en a besoin. Valeurs de test seulement.
"""

from __future__ import annotations

import pytest

from traderia.storage.db.backup import LocalTools

PASSWORD = "test-only-not-a-secret-7f3c"


def _tools() -> LocalTools:
    return LocalTools(host="127.0.0.1", port=5445, user="postgres", password=PASSWORD)


@pytest.mark.parametrize("show", [repr, str], ids=["repr", "str"])
def test_the_representation_does_not_contain_the_password(show: object) -> None:
    assert callable(show)
    assert PASSWORD not in show(_tools())


@pytest.mark.parametrize("show", [repr, str], ids=["repr", "str"])
def test_the_representation_still_names_the_server(show: object) -> None:
    assert callable(show)
    shown = show(_tools())
    assert "127.0.0.1" in shown
    assert "5445" in shown


def test_the_password_stays_available_to_the_child_process() -> None:
    assert _tools().password == PASSWORD


def test_the_password_is_still_optional() -> None:
    assert LocalTools(host="127.0.0.1", port=5445, user="postgres").password is None
