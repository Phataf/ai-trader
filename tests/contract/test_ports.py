"""Le secret ne fuit ni par repr, ni par str, ni par format, ni par pickle."""

from __future__ import annotations

import pickle

import pytest

from traderia.core.ports import InMemorySecretStore, ScopedSecretStore, SecretAccessDeniedError, SecretValue


def test_secret_value_never_prints() -> None:
    s = SecretValue("hunter2-very-secret")
    assert "hunter2" not in repr(s) and "hunter2" not in str(s) and "hunter2" not in f"{s}"
    assert s.reveal() == "hunter2-very-secret"
    with pytest.raises(TypeError):
        pickle.dumps(s)


def test_in_memory_store_raises_on_missing() -> None:
    store = InMemorySecretStore({"xm-demo-a.password": "x"})
    assert store.exists("xm-demo-a.password")
    with pytest.raises(KeyError):
        store.get("xm-demo-b.password")


def test_scoped_store_restricts_a_service_to_its_prefixes() -> None:
    inner = InMemorySecretStore({"xm-demo-a.password": "x", "xm-demo-b.password": "y", "hmac.order-2026-12": "k"})
    connector_a = ScopedSecretStore(inner, "connector-xm-demo-a", ["xm-demo-a."])
    assert connector_a.get("xm-demo-a.password").reveal() == "x"
    with pytest.raises(SecretAccessDeniedError):
        connector_a.get("xm-demo-b.password")
    with pytest.raises(SecretAccessDeniedError):
        connector_a.exists("hmac.order-2026-12")
    with pytest.raises(ValueError, match="invalide"):
        connector_a.get("../xm-demo-a.password")
    with pytest.raises(ValueError, match="point"):
        ScopedSecretStore(inner, "bad", ["xm-demo-a"])


def test_missing_secret_error_does_not_echo_the_name() -> None:
    with pytest.raises(KeyError) as exc:
        InMemorySecretStore().get("xm-demo-a.password")
    assert "xm-demo-a" not in str(exc.value)
