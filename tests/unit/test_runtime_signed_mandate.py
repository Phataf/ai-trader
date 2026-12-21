"""Mandat des fermetures d'un compte simulé (``traderia.runtime.signed_mandate``) : dernier signé, même expiré.

Un registre illisible est un échec **connu** : ``None``, avec un avertissement. Sinon la boucle le prendrait pour un
défaut, arrêterait le compte, et les sorties dues ne partiraient plus. Toute autre erreur reste un défaut.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from structlog.testing import capture_logs

from tests.factories import NOW, mandate
from traderia.control.registry import LastSigned
from traderia.core.contracts import Mandate
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.runtime.signed_mandate import KNOWN_READ_ERRORS, SimulatedLastMandate
from traderia.runtime.simulated_facts import SimulatedFactsRefusedError
from traderia.storage.chained_log import ChainIntegrityError, LockTimeoutError, MigratedLogError

pytestmark = pytest.mark.unit

A = "xm-demo-a"


class Registry:
    def __init__(self, *signed: LastSigned[Mandate], error: Exception | None = None) -> None:
        self.signed, self.error = list(signed), error
        self.asked: list[datetime] = []

    def last_signed_entries(self, now: datetime) -> list[LastSigned[Mandate]]:
        self.asked.append(now)
        if self.error is not None:
            raise self.error
        return self.signed


def reader(registry: Registry, *, environment: EnvironmentKind = EnvironmentKind.SIMULATION) -> SimulatedLastMandate:
    return SimulatedLastMandate(environment=environment, account_ref=A, registry=registry, clock=FixedClock(NOW))


@pytest.mark.parametrize("expired", [False, True])
def test_the_last_signed_mandate_counts_even_expired(expired: bool) -> None:
    registry = Registry(LastSigned(document=mandate(), expired=expired))
    assert reader(registry).read() == mandate()
    assert registry.asked == [NOW]


def test_no_mandate_or_two_give_none() -> None:
    other = mandate(mandate_id="m2-demo", valid_until=NOW + timedelta(days=5))
    foreign = mandate(mandate_id="m3-demo", account_refs=("xm-demo-b",))
    assert reader(Registry()).read() is None
    assert reader(Registry(LastSigned(document=foreign, expired=False))).read() is None
    both = [LastSigned(document=document, expired=False) for document in (mandate(), other)]
    assert reader(Registry(*both)).read() is None


@pytest.mark.parametrize(
    "error",
    [
        ChainIntegrityError("chaînage rompu"),
        MigratedLogError("migré"),
        LockTimeoutError("verrou"),
        PermissionError("fichier"),
        OperationalError("requête", {}, Exception("adresse-de-la-base")),
    ],
    ids=lambda error: type(error).__name__,
)
def test_an_unreadable_registry_is_a_known_failure_told_by_its_type(error: Exception) -> None:
    with capture_logs() as logs:
        assert reader(Registry(error=error)).read() is None
    assert logs == [
        {
            "event": "signed_mandate.unread",
            "log_level": "warning",
            "account_ref": A,
            "error_type": type(error).__name__,
        }
    ]


def test_the_known_failures_are_a_closed_list() -> None:
    assert (ChainIntegrityError, OSError, SQLAlchemyError) == KNOWN_READ_ERRORS


def test_any_other_error_stays_a_defect() -> None:
    with pytest.raises(KeyError):
        reader(Registry(error=KeyError("inattendu"))).read()


@pytest.mark.parametrize("environment", [kind for kind in EnvironmentKind if kind is not EnvironmentKind.SIMULATION])
def test_the_rule_of_the_expired_mandate_is_for_a_simulation_only(environment: EnvironmentKind) -> None:
    with pytest.raises(SimulatedFactsRefusedError, match="SIMULATION"):
        reader(Registry(), environment=environment)
