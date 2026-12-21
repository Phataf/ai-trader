"""Mandat du registre d'un compte (PR-A1, ADR 0044) : ``register_mandate_for_account``.

Le registre d'un compte se tient sur le dernier mandat signé qui cite ce compte, même expiré (décision MANDAT-EXPIRÉ).
Comme ``mandate_for_account`` du côté des mandats en vigueur : exactement un candidat le donne, avec son marqueur
d'échéance ; aucun ou plusieurs donnent ``None`` (échec fermé, ``MANDATE_MISSING``). Plusieurs candidats laissent un
avertissement qui ne porte que les identifiants des mandats.

« Préférer celui en vigueur » n'est **pas** codé : pendant un changement de mandat avec des positions ouvertes, le
choix du registre suivi est une question au propriétaire.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from structlog.testing import capture_logs

from tests.factories import mandate
from traderia.control_service.mandate_facts import RegisterMandate, register_mandate_for_account
from traderia.core.contracts import Mandate

pytestmark = pytest.mark.unit


@dataclass(frozen=True)
class Signed:
    document: Mandate
    expired: bool


def signed(mandate_id: str, *accounts: str, expired: bool = False) -> Signed:
    return Signed(document=mandate(mandate_id=mandate_id, account_refs=accounts), expired=expired)


@pytest.mark.parametrize("expired", [False, True], ids=["in-force", "expired"])
def test_exactly_one_candidate_gives_it_with_its_expired_flag(expired: bool) -> None:
    mine = signed("m1-demo", "xm-demo-a", expired=expired)
    other = signed("m2-demo", "xm-demo-b")
    assert register_mandate_for_account([mine, other], "xm-demo-a") == RegisterMandate(
        mandate=mine.document, expired=expired
    )


def test_a_mandate_citing_several_accounts_is_a_candidate_for_each() -> None:
    shared = signed("m1-demo", "xm-demo-a", "xm-demo-b")
    for account_ref in ("xm-demo-a", "xm-demo-b"):
        found = register_mandate_for_account([shared], account_ref)
        assert found is not None and found.mandate == shared.document


@pytest.mark.parametrize(
    "candidates",
    [[], [signed("m2-demo", "xm-demo-b")]],
    ids=["empty", "other-account"],
)
def test_no_candidate_gives_none(candidates: list[Signed]) -> None:
    assert register_mandate_for_account(candidates, "xm-demo-a") is None


@pytest.mark.parametrize(
    "candidates",
    [
        [signed("m1-demo", "xm-demo-a", expired=True), signed("m2-demo", "xm-demo-a")],  # changement de mandat
        [signed("m1-demo", "xm-demo-a"), signed("m2-demo", "xm-demo-a")],
        [signed("m1-demo", "xm-demo-a", expired=True), signed("m2-demo", "xm-demo-a", expired=True)],
    ],
    ids=["expired-and-in-force", "two-in-force", "two-expired"],
)
def test_two_candidates_give_none_and_a_warning_naming_only_the_mandates(candidates: list[Signed]) -> None:
    with capture_logs() as logs:
        assert register_mandate_for_account(candidates, "xm-demo-a") is None
    [entry] = [e for e in logs if e["event"] == "register_mandate_ambiguous"]
    assert entry["log_level"] == "warning"
    assert set(entry) == {"event", "log_level", "mandate_ids"}
    assert entry["mandate_ids"] == ["m1-demo", "m2-demo"]


def test_a_single_candidate_leaves_no_warning() -> None:
    with capture_logs() as logs:
        register_mandate_for_account([signed("m1-demo", "xm-demo-a")], "xm-demo-a")
    assert not [e for e in logs if e["event"] == "register_mandate_ambiguous"]
