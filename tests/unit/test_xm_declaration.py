"""Ce que le propriétaire déclare se juge avant toute lecture du compte (ADR 0058, § 7, étape 3)."""

from __future__ import annotations

from dataclasses import replace
from typing import Final

import pytest

from tests.simulation_support import session_account
from traderia.config.simulation_service import FictitiousBroker
from traderia.control_service.xm_declaration import (
    LARGEST_MAGIC,
    SMALLEST_MAGIC,
    DeclarationRefusedError,
    DeclaredHour,
    XmDeclaration,
    require_declaration,
)
from traderia.mt5.timestamps import TimestampConvention

pytestmark = pytest.mark.unit

GOOD: Final = XmDeclaration(account=session_account(), hour=DeclaredHour.SERVER_LOCAL, magic=101)


def refused(declared: XmDeclaration) -> tuple[str, ...]:
    with pytest.raises(DeclarationRefusedError) as error:
        require_declaration(declared)
    return error.value.refusals


def test_an_account_whose_hour_is_measured_is_accepted() -> None:
    require_declaration(GOOD)


@pytest.mark.parametrize(
    ("hour", "said"),
    [(None, "heure du serveur non déclarée"), (DeclaredHour.UTC, "heure du serveur déclarée en UTC")],
    ids=["non-declaree", "utc"],
)
def test_an_hour_that_would_not_be_measured_is_refused(hour: DeclaredHour | None, said: str) -> None:
    """Même pour un compte simulé : sous l'heure UTC, celle des positions serait fausse sans aucune erreur."""
    [reason] = refused(replace(GOOD, hour=hour))
    assert said in reason


def test_the_two_declared_hours_are_those_the_reader_knows() -> None:
    """Une troisième valeur d'un côté passerait sans être jugée de l'autre."""
    assert {one.value for one in DeclaredHour} == {one.value for one in TimestampConvention}


@pytest.mark.parametrize("magic", [SMALLEST_MAGIC, LARGEST_MAGIC])
def test_the_two_ends_of_the_program_number_are_accepted(magic: int) -> None:
    require_declaration(replace(GOOD, magic=magic))


@pytest.mark.parametrize("magic", [0, -1, LARGEST_MAGIC + 1], ids=["a-la-main", "negatif", "trop-grand"])
def test_a_program_number_out_of_bounds_is_refused(magic: int) -> None:
    """0 est le numéro des ordres passés à la main : une position du propriétaire passerait pour la nôtre."""
    [reason] = refused(replace(GOOD, magic=magic))
    assert "numéro du programme" in reason
    assert str(magic) not in reason  # le refus nomme le fait, jamais la valeur


def test_the_bounds_are_those_of_the_simulation() -> None:
    schema = FictitiousBroker.model_json_schema()["properties"]["magic"]
    assert (schema["minimum"], schema["maximum"]) == (SMALLEST_MAGIC, LARGEST_MAGIC)


def test_every_reason_is_said_at_once() -> None:
    assert len(refused(replace(GOOD, hour=None, magic=0))) == 2
