"""Le secret ne fuit ni par repr, ni par str, ni par format, ni par pickle."""

from __future__ import annotations

import pickle

import pytest

from traderia.core.ports import InMemorySecretStore, SecretValue


def test_secret_value_never_prints():
    s = SecretValue("hunter2-very-secret")
    assert "hunter2" not in repr(s) and "hunter2" not in str(s) and "hunter2" not in f"{s}"
    assert s.reveal() == "hunter2-very-secret"
    with pytest.raises(TypeError):
        pickle.dumps(s)


def test_in_memory_store_raises_on_missing():
    store = InMemorySecretStore({"xm-demo-a.password": "x"})
    assert store.exists("xm-demo-a.password")
    with pytest.raises(KeyError):
        store.get("xm-real-1.password")
