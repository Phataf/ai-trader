"""Coffre-fort (jalon 1.1, étape 3) : DPAPI, keyring, vue en lecture, repli. Les essais Windows réels tournent sur le
poste et sur la CI Windows ; S2 (compte de service) est décrite dans docs/runbook/experiences-s1-s3.md."""

from __future__ import annotations

import re
import sys
import uuid
from pathlib import Path

import pytest

from traderia.core.ports import SecretValue
from traderia.vault import (
    DpapiFileSecretStore,
    DpapiUnavailableError,
    KeyringSecretStore,
    ReadOnlySecretStore,
    SecretNotFoundError,
    acl,
    dpapi,
    open_secret_store,
)

CANARY = "traderia-canary-" + uuid.uuid4().hex  # valeur factice, sans valeur


@pytest.mark.windows
def test_dpapi_round_trip_and_entropy_binding() -> None:
    blob = dpapi.protect(CANARY.encode())
    assert CANARY.encode() not in blob
    assert dpapi.unprotect(blob) == CANARY.encode()
    with pytest.raises(DpapiUnavailableError):
        dpapi.unprotect(blob, entropy=b"another-application")


@pytest.mark.skipif(sys.platform == "win32", reason="vérifie le refus hors Windows")
def test_dpapi_is_refused_outside_windows() -> None:
    with pytest.raises(DpapiUnavailableError):
        dpapi.protect(b"x")


@pytest.mark.windows
def test_dpapi_file_store_persists_across_instances(tmp_path: Path) -> None:
    store = DpapiFileSecretStore(tmp_path / "vault")
    store.set("s2.canary", SecretValue(CANARY))
    assert CANARY.encode() not in (tmp_path / "vault" / "s2.canary.dpapi").read_bytes()
    reopened = DpapiFileSecretStore(tmp_path / "vault")  # « redémarrage »
    assert reopened.exists("s2.canary")
    assert reopened.get("s2.canary").reveal() == CANARY
    reopened.delete("s2.canary")
    assert not reopened.exists("s2.canary")
    with pytest.raises(SecretNotFoundError):
        reopened.get("s2.canary")
    assert not list((tmp_path / "vault").glob(".tmp-*")), "écriture atomique : aucun fichier temporaire laissé"


@pytest.mark.windows
def test_keyring_round_trip_on_windows_credential_manager() -> None:
    assert KeyringSecretStore.usable()
    store = KeyringSecretStore(service="traderia-test-" + uuid.uuid4().hex[:8])
    name = "s2.canary"
    try:
        store.set(name, SecretValue(CANARY))
        assert store.exists(name)
        assert store.get(name).reveal() == CANARY
    finally:
        store.delete(name)
    assert not store.exists(name)


def test_secret_names_are_validated_before_any_access(tmp_path: Path) -> None:
    store = DpapiFileSecretStore(tmp_path)
    for bad in ("../escape", "UPPER", "a", "x/y.z"):
        with pytest.raises(ValueError, match="nom de secret"):
            store.exists(bad)


def test_read_only_view_reports_reads_and_cannot_write(tmp_path: Path) -> None:
    seen: list[str] = []

    class Inner:
        def get(self, name: str) -> SecretValue:
            return SecretValue(CANARY)

        def exists(self, name: str) -> bool:
            return True

    view = ReadOnlySecretStore(Inner(), on_read=lambda v: seen.append(str(v.reveal())))
    assert view.get("hmac.order-2026-12").reveal() == CANARY and seen == [CANARY]
    assert not hasattr(view, "set") and not hasattr(view, "delete")


def test_store_selection_falls_back_to_dpapi_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(KeyringSecretStore, "usable", classmethod(lambda cls: False))
    kind, store = open_secret_store("auto", tmp_path)
    assert kind == "dpapi-file" and isinstance(store, DpapiFileSecretStore)
    kind, _ = open_secret_store("dpapi-file", tmp_path)
    assert kind == "dpapi-file"


@pytest.mark.windows
def test_vault_directory_and_files_are_reserved_to_current_account(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    DpapiFileSecretStore(vault).set("s2.canary", SecretValue(CANARY))
    sid = acl.current_user_sid()
    for path, inherit in ((vault, "OICI"), (vault / "s2.canary.dpapi", "")):
        sddl = acl.dacl_sddl(path)
        assert sddl.startswith("D:P"), sddl  # liste protégée : aucun héritage
        aces = re.findall(r"\(([^)]*)\)", sddl)
        assert len(aces) == 1, sddl  # ni Administrateurs, ni Système, ni Utilisateurs
        kind, flags, _rights, *_, trustee = aces[0].split(";")
        assert kind == "A" and flags == inherit, sddl
        assert trustee == sid or (trustee == "LA" and sid.endswith("-500")), sddl


@pytest.mark.windows
def test_vault_refuses_a_preexisting_directory_open_to_others(tmp_path: Path) -> None:
    loose = tmp_path / "loose"
    loose.mkdir()  # droits hérités du répertoire temporaire
    with pytest.raises(acl.AclError, match="réservé"):
        DpapiFileSecretStore(loose).set("s2.canary", SecretValue(CANARY))
