"""Exclusivité du gardien par identité de compte (E4, P2) : la forme exécutable de ``LeaseRule.mqh`` et du passage
``ClaimLease`` de ``Guardian.mq5``. Ces tests fixent le comportement attendu ; ils ne prouvent rien du code MQL5 ni des
variables globales du terminal (hypothèse H-GUARD-07, à éprouver à l'étape 5 du protocole de qualification).
"""

from __future__ import annotations

import itertools
from collections.abc import Callable

import pytest

from tests.guardian_lease_support import (
    LEASE_EVENTS,
    LEASE_EXPIRY_SPAN,
    LEASE_SECONDS,
    LEASE_TOKEN_LIMIT,
    GuardianLease,
    LeaseAction,
    LeaseState,
    TerminalVariables,
    account_key,
    lease_action,
    lease_expiry,
    lease_name,
    lease_token,
    lease_valid,
    lease_word,
)

pytestmark = pytest.mark.unit

KEY = account_key(1001, "Demo-Server")


def guardian(variables: TerminalVariables, key: str = KEY) -> GuardianLease:
    return GuardianLease(variables, key)


def holders(variables: TerminalVariables, *guardians: GuardianLease) -> list[GuardianLease]:
    """Instances qui se croient titulaires et dont le mot est bien celui de la variable."""
    return [g for g in guardians if g.state is LeaseState.OWNER and variables.values.get(g.name) == float(g.word)]


class RacingVariables(TerminalVariables):
    """Fait passer une autre instance entre la lecture et la comparaison-échange de la première."""

    def __init__(self) -> None:
        super().__init__()
        self.cut_in: list[Callable[[], object]] = []

    def set_on_condition(self, name: str, value: float, check: float) -> bool:
        if self.cut_in and not name.endswith("_n"):
            self.cut_in.pop(0)()
        return super().set_on_condition(name, value, check)


# --- mot du bail ------------------------------------------------------------------------------------------------------


def test_the_word_packs_token_and_expiry_exactly_in_a_double() -> None:
    largest = lease_word(LEASE_TOKEN_LIMIT - 1, LEASE_EXPIRY_SPAN - 1)
    assert largest < 2**52
    assert int(float(largest)) == largest
    assert lease_token(largest) == LEASE_TOKEN_LIMIT - 1
    assert lease_expiry(largest) == LEASE_EXPIRY_SPAN - 1
    assert (lease_token(lease_word(7, 1234)), lease_expiry(lease_word(7, 1234))) == (7, 1234)


@pytest.mark.parametrize("word", [0, -1, 5, lease_word(LEASE_TOKEN_LIMIT, 1)])
def test_a_word_this_rule_never_writes_is_not_valid(word: int) -> None:
    assert not lease_valid(word)


def test_the_identity_is_login_and_server_and_never_shows_them() -> None:
    assert account_key(1001, "Demo-Server") != account_key(1001, "Other-Server")
    assert account_key(1001, "Demo-Server") != account_key(1002, "Demo-Server")
    name = lease_name(KEY)
    assert "1001" not in name and "Demo" not in name
    assert len(name) <= 63 - len("_n")  # limite d'un nom de variable globale du terminal


# --- règle pure -------------------------------------------------------------------------------------------------------


def test_the_rule_never_lets_a_lost_guardian_back() -> None:
    for token, held, found, now in itertools.product(
        (1, 2), (0, lease_word(1, 110)), (0, -1, lease_word(1, 110)), (0, 500)
    ):
        assert lease_action(LeaseState.LOST, token, held, found, now) is LeaseAction.STAY_LOST


def test_an_owner_renews_only_its_own_untouched_word() -> None:
    held = lease_word(1, 110)
    assert lease_action(LeaseState.OWNER, 1, held, held, 105) is LeaseAction.RENEW
    assert (
        lease_action(LeaseState.OWNER, 1, held, held, 500) is LeaseAction.RENEW
    )  # en retard, mais personne ne l'a pris
    for found in (0, -1, lease_word(2, 140), lease_word(1, 120)):
        assert lease_action(LeaseState.OWNER, 1, held, found, 105) is LeaseAction.LOSE


def test_a_waiting_guardian_takes_only_a_free_expired_or_own_lease() -> None:
    other = lease_word(1, 110)
    assert lease_action(LeaseState.WAITING, 2, 0, 0, 100) is LeaseAction.ACQUIRE
    assert lease_action(LeaseState.WAITING, 2, 0, other, 109) is LeaseAction.REFUSE
    assert lease_action(LeaseState.WAITING, 2, 0, other, 110) is LeaseAction.ACQUIRE
    assert lease_action(LeaseState.WAITING, 1, 0, other, 100) is LeaseAction.ACQUIRE
    for unknown in (-1, 5, lease_word(LEASE_TOKEN_LIMIT, 1)):
        assert lease_action(LeaseState.WAITING, 2, 0, unknown, 10**6) is LeaseAction.REFUSE


# --- passage du gardien -----------------------------------------------------------------------------------------------


def test_one_guardian_acquires_and_a_second_is_refused_and_sends_nothing() -> None:
    variables = TerminalVariables()
    first, second = guardian(variables), guardian(variables)
    assert first.claim(100)
    assert not second.claim(100)
    assert not second.may_send(105)
    assert second.state is LeaseState.WAITING
    assert "GUARDIAN_NOT_EXCLUSIVE" in second.events and second.alerts
    assert first.token != second.token
    assert holders(variables, first, second) == [first]


def test_an_acquisition_race_has_exactly_one_winner() -> None:
    variables = RacingVariables()
    first, second = guardian(variables), guardian(variables)
    variables.cut_in.append(lambda: second.claim(100))
    assert not first.claim(100)
    assert second.state is LeaseState.OWNER
    assert first.state is LeaseState.WAITING
    assert "GUARDIAN_NOT_EXCLUSIVE" in first.events
    assert holders(variables, first, second) == [second]


@pytest.mark.parametrize("order", list(itertools.permutations(range(4))))
def test_whatever_the_order_one_guardian_holds_the_lease(order: tuple[int, ...]) -> None:
    variables = TerminalVariables()
    guardians = [guardian(variables) for _ in range(4)]
    results = [guardians[i].claim(100) for i in order]
    assert results.count(True) == 1
    assert len(holders(variables, *guardians)) == 1


def test_an_expired_lease_is_taken_over_and_the_old_holder_stops_for_good() -> None:
    variables = TerminalVariables()
    old, new = guardian(variables), guardian(variables)
    assert old.claim(100)  # bail jusqu'à 110, puis plus aucun renouvellement : instance figée
    assert not new.claim(100 + LEASE_SECONDS - 1)
    assert new.claim(100 + LEASE_SECONDS)
    assert not old.may_send(111)
    assert old.state is LeaseState.LOST and "GUARDIAN_EXCLUSIVITY_LOST" in old.events and old.alerts
    new.release()
    assert variables.values[new.name] == 0.0
    assert not old.claim(200)  # libre, mais une instance qui a perdu ne se bat jamais
    assert old.state is LeaseState.LOST
    assert holders(variables, old, new) == []


@pytest.mark.parametrize("renewal_first", [True, False])
def test_a_takeover_and_a_late_renewal_never_both_win(renewal_first: bool) -> None:
    variables = RacingVariables()
    old, new = guardian(variables), guardian(variables)
    assert old.claim(100)  # expiré à 110 ; à 115, le nouveau lit ce mot et veut le prendre
    if renewal_first:
        variables.cut_in.append(lambda: old.claim(115))
        assert not new.claim(115)
        assert holders(variables, old, new) == [old]
    else:
        assert new.claim(115)
        assert not old.claim(115)
        assert old.state is LeaseState.LOST
        assert holders(variables, old, new) == [new]


def test_a_stalled_holder_nobody_replaced_renews_its_own_token() -> None:
    variables = TerminalVariables()
    holder = guardian(variables)
    assert holder.claim(100)
    assert holder.may_send(100 + 5 * LEASE_SECONDS)  # expiré, mais intact : le jeton est le sien
    assert holder.state is LeaseState.OWNER


def test_a_chart_change_keeps_the_instance_and_its_lease() -> None:
    variables = TerminalVariables()
    holder, other = guardian(variables), guardian(variables)
    assert holder.claim(100)
    token = holder.token
    holder.release(keeps_instance=True)  # REASON_CHARTCHANGE ou REASON_PARAMETERS : mêmes globales
    assert variables.values[holder.name] == float(holder.word)
    assert not other.claim(101)
    assert holder.claim(101) and holder.token == token


def test_a_restarted_instance_waits_for_the_expiry_unless_the_lease_was_freed() -> None:
    variables = TerminalVariables()
    crashed = guardian(variables)
    assert crashed.claim(100)  # rechargé sans OnDeinit : le bail reste écrit
    restarted = guardian(variables)
    assert not restarted.claim(105)
    assert restarted.claim(110)

    variables = TerminalVariables()
    removed = guardian(variables)
    assert removed.claim(100)
    removed.release()
    restarted = guardian(variables)
    assert restarted.claim(101)
    assert restarted.token != removed.token


def test_a_stale_instance_is_blocked_before_each_send() -> None:
    variables = TerminalVariables()
    stale, new = guardian(variables), guardian(variables)
    assert stale.claim(100)
    assert new.claim(100 + LEASE_SECONDS)
    sent = [stale.may_send(now) for now in range(111, 200, 7)]
    assert sent == [False] * len(sent)
    assert new.may_send(115)


def test_a_changed_account_identity_loses_the_lease() -> None:
    variables = TerminalVariables()
    holder = guardian(variables)
    assert holder.claim(100)
    holder.account_changed()
    assert holder.state is LeaseState.LOST
    assert not holder.may_send(101)
    assert variables.values[holder.name] == float(holder.word)  # il ne touche plus à la variable
    successor = guardian(variables)
    assert successor.claim(100 + LEASE_SECONDS)


def test_two_account_identities_have_two_leases() -> None:
    variables = TerminalVariables()
    first = guardian(variables, account_key(1001, "Demo-Server"))
    second = guardian(variables, account_key(1001, "Other-Server"))
    assert first.claim(100) and second.claim(100)
    assert first.name != second.name


def test_an_unreadable_or_failed_write_changes_nothing() -> None:
    variables = TerminalVariables()
    holder = guardian(variables)
    assert holder.claim(100)
    variables.unreadable.add(holder.name)
    assert not holder.may_send(101)
    assert holder.state is LeaseState.OWNER and "LEASE_UNREADABLE" in holder.events
    variables.unreadable.clear()
    variables.failing_writes.add(holder.name)
    assert not holder.may_send(102)
    assert holder.state is LeaseState.OWNER and "LEASE_WRITE_FAILED" in holder.events
    variables.failing_writes.clear()
    assert holder.may_send(103)


def test_a_foreign_value_is_never_taken_over() -> None:
    variables = TerminalVariables()
    waiting = guardian(variables)
    variables.temp(waiting.name)
    variables.values[waiting.name] = 0.5
    assert not waiting.claim(10**6)
    assert waiting.state is LeaseState.WAITING


def test_the_token_counter_is_exhausted_without_acting() -> None:
    variables = TerminalVariables()
    late = guardian(variables)
    variables.temp(late.name + "_n")
    variables.values[late.name + "_n"] = float(LEASE_TOKEN_LIMIT - 1)
    assert not late.claim(100)
    assert late.token == 0 and "LEASE_TOKEN_UNAVAILABLE" in late.events


def test_events_are_the_named_codes() -> None:
    variables = TerminalVariables()
    first, second = guardian(variables), guardian(variables)
    first.claim(100)
    second.claim(100)
    second.claim(100 + LEASE_SECONDS)
    first.claim(111)
    assert set(first.events + second.events) <= set(LEASE_EVENTS)
