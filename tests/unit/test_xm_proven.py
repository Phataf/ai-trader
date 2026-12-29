"""Le gardien qualifié et la fermeture par numéro ne s'affirment que devant le courtier factice."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from tests.fake_broker_support import make_broker
from tests.unit.test_xm_assembly import Service
from traderia.mt5.fake_broker import FakeBroker
from traderia.runtime.xm_assembly import assemble
from traderia.runtime.xm_proven import UnprovenClaimError, refuse_unproven_claims

pytestmark = pytest.mark.unit

CLAIMS = ["guardian_qualified", "close_by_ticket_proven"]


class Derived(FakeBroker):
    """Se dit simulée, et n'est pas le courtier factice."""


def others() -> list[object]:
    return [object(), Derived.__new__(Derived), SimpleNamespace(data_origin="SIMULATED")]


def claimed(*names: str) -> dict[str, bool]:
    return {name: name in names for name in CLAIMS}


def test_the_fake_broker_may_claim_both() -> None:
    refuse_unproven_claims(make_broker(), **claimed(*CLAIMS))


@pytest.mark.parametrize("claim", CLAIMS)
@pytest.mark.parametrize("other", others(), ids=["inconnu", "derive", "se-dit-simule"])
def test_any_other_broker_refuses_each_claim_by_its_name(other: object, claim: str) -> None:
    with pytest.raises(UnprovenClaimError, match=f": {claim}$"):
        refuse_unproven_claims(other, **claimed(claim))


@pytest.mark.parametrize("other", others(), ids=["inconnu", "derive", "se-dit-simule"])
def test_another_broker_that_claims_nothing_passes_this_lock(other: object) -> None:
    refuse_unproven_claims(other, **claimed())


@pytest.mark.parametrize("vague", [None, 0, "", "non"])
def test_only_false_denies_a_claim(vague: Any) -> None:
    with pytest.raises(UnprovenClaimError):
        refuse_unproven_claims(object(), guardian_qualified=vague)


@pytest.mark.parametrize("qualified", [True, False], ids=["les-deux", "la-fermeture-seule"])
def test_the_assembly_asks_before_anything_else(qualified: bool) -> None:
    """Ce sol n'a que son courtier : toute autre lecture lèverait ``AttributeError``. ``XmGround`` refuserait ce
    courtier lui aussi ; ce verrou tient sans lui."""
    ground = SimpleNamespace(broker=Derived.__new__(Derived))
    named = "close_by_ticket_proven, guardian_qualified" if qualified else "close_by_ticket_proven"
    nothing = cast(Any, None)
    with pytest.raises(UnprovenClaimError, match=f": {named}$"):
        assemble(
            cast(Any, ground),
            session=nothing,
            connection=nothing,
            control=nothing,
            execution=nothing,
            keyring=nothing,
            kill_switch=nothing,
            alerts=nothing,
            rules=Service._rules(qualified),
            world=nothing,
            awaited=nothing,
        )
