"""Mandat des fermetures d'un compte XM (``runtime.xm_mandate``) : relu à chaque passage, et jamais supposé."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta

import pytest
from sqlalchemy.exc import OperationalError
from structlog.testing import capture_logs

from tests.factories import NOW, mandate
from tests.unit.test_runtime_signed_mandate import Registry
from traderia.control.registry import LastSigned
from traderia.control_service.xm_loop import BaseLostError
from traderia.core.ports import FixedClock
from traderia.runtime.xm_failures import XmFailures
from traderia.runtime.xm_mandate import XmLastMandate
from traderia.storage.chained_log import ChainIntegrityError, LockTimeoutError

pytestmark = pytest.mark.unit

A = "xm-demo-a"


def reader(registry: Registry, seconds: Callable[[], float] = lambda: 0.0) -> XmLastMandate:
    failures = XmFailures(account_ref=A, lease_taken=lambda: False)
    return XmLastMandate(registry, account_ref=A, clock=FixedClock(NOW), failures=failures, monotonic=seconds)


@pytest.mark.parametrize("expired", [False, True])
def test_the_last_signed_mandate_counts_even_expired(expired: bool) -> None:
    last = reader(Registry(LastSigned(document=mandate(), expired=expired)))
    assert last.current() is None
    assert last.read() and last.current() == mandate()


def test_a_replaced_then_withdrawn_mandate_counts_without_a_restart() -> None:
    registry = Registry(LastSigned(document=mandate(), expired=False))
    last, replaced = reader(registry), mandate(valid_until=NOW + timedelta(days=5))
    assert last.read()
    registry.signed = [LastSigned(document=replaced, expired=False)]
    assert last.read() and last.current() == replaced
    registry.signed = []
    assert last.read() and last.current() is None


def test_two_mandates_for_one_account_give_none() -> None:
    other = mandate(mandate_id="m2-demo")
    last = reader(Registry(*(LastSigned(document=document, expired=False) for document in (mandate(), other))))
    assert last.read() and last.current() is None


@pytest.mark.parametrize(
    "error", [ChainIntegrityError("rompu"), LockTimeoutError("verrou")], ids=lambda error: type(error).__name__
)
def test_an_unreadable_registry_is_a_known_failure_and_keeps_no_mandate(error: Exception) -> None:
    registry = Registry(LastSigned(document=mandate(), expired=False))
    last = reader(registry)
    assert last.read()
    registry.error = error
    with capture_logs() as logs:
        assert not last.read()
    assert last.current() is None
    assert [(log["event"], log["error_type"]) for log in logs] == [("xm_mandate.unread", type(error).__name__)]


def test_an_unreadable_mandate_is_critical_at_once_then_every_five_minutes_and_says_its_end() -> None:
    """Aucune autre alerte ne couvre une fermeture que ce mandat aurait exigée."""
    registry, seconds = Registry(LastSigned(document=mandate(), expired=False)), [0.0]
    last = reader(registry, lambda: seconds[0])
    registry.error = LockTimeoutError("verrou")
    with capture_logs() as logs:
        for now in (0.0, 2.0, 299.0, 300.0):
            seconds[0] = now
            assert not last.read()
        registry.error = None
        assert last.read() and last.read()
    assert [(log["event"], log["log_level"]) for log in logs] == [
        ("xm_mandate.unread", "critical"),
        ("xm_mandate.unread", "critical"),
        ("xm_mandate.read_again", "info"),
    ]


def test_a_lost_base_interrupts_the_pass() -> None:
    lost = OperationalError("requête", {}, Exception("liaison"), connection_invalidated=True)
    with pytest.raises(BaseLostError):
        reader(Registry(error=lost)).read()


def test_any_other_error_stays_a_defect() -> None:
    with pytest.raises(KeyError):
        reader(Registry(error=KeyError("inattendu"))).read()
