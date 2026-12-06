"""Implémentations de ``SecretStore`` (ADR 0007) : Gestionnaire d'identification Windows via ``keyring``, ou fichiers
chiffrés par DPAPI en repli. Les services n'en reçoivent qu'une vue en lecture ; l'écriture est réservée à la CLI
d'administration (``traderia vault set``, saisie masquée)."""

from __future__ import annotations

import contextlib
import os
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Final, Literal, Protocol

from traderia.core.ports import SecretStore, SecretValue, check_secret_name

from . import acl, dpapi

KEYRING_SERVICE: Final = "traderia"
StoreKind = Literal["keyring", "dpapi-file"]


class SecretNotFoundError(KeyError):
    """Secret absent du coffre (le nom seul est cité, jamais une valeur)."""


class WritableSecretStore(SecretStore, Protocol):
    def set(self, name: str, value: SecretValue) -> None: ...

    def delete(self, name: str) -> None: ...


def _text(value: SecretValue) -> str:
    raw = value.reveal()
    return raw.decode("utf-8") if isinstance(raw, bytes) else raw


class KeyringSecretStore:
    """Gestionnaire d'identification Windows (DPAPI du compte courant) via ``keyring``."""

    def __init__(self, service: str = KEYRING_SERVICE) -> None:
        import keyring  # noqa: PLC0415 - dépendance Windows optionnelle (extra mt5)

        self._keyring = keyring
        self._service = service

    @staticmethod
    def backend_name() -> str:
        import keyring  # noqa: PLC0415

        backend = keyring.get_keyring()
        return f"{type(backend).__module__}.{type(backend).__name__}"

    @classmethod
    def usable(cls) -> bool:
        try:
            name = cls.backend_name()
        except ImportError:
            return False
        return not any(bad in name for bad in ("fail", "null", "chainer.ChainerBackend"))

    def get(self, name: str) -> SecretValue:
        value = self._keyring.get_password(self._service, check_secret_name(name))
        if value is None:
            raise SecretNotFoundError(name)
        return SecretValue(value)

    def exists(self, name: str) -> bool:
        return self._keyring.get_password(self._service, check_secret_name(name)) is not None

    def set(self, name: str, value: SecretValue) -> None:
        self._keyring.set_password(self._service, check_secret_name(name), _text(value))

    def delete(self, name: str) -> None:
        with contextlib.suppress(self._keyring.errors.PasswordDeleteError):
            self._keyring.delete_password(self._service, check_secret_name(name))


class DpapiFileSecretStore:
    """Un fichier ``<nom>.dpapi`` par secret, chiffré par DPAPI (portée utilisateur), écrit de façon atomique. Le
    répertoire, créé au premier secret, est réservé au compte courant (héritage retiré, droits NTFS du seul compte)."""

    def __init__(self, directory: Path) -> None:
        self._dir = directory

    def _path(self, name: str) -> Path:
        return self._dir / f"{check_secret_name(name)}.dpapi"

    def get(self, name: str) -> SecretValue:
        path = self._path(name)
        if not path.exists():
            raise SecretNotFoundError(name)
        return SecretValue(dpapi.unprotect(path.read_bytes()).decode("utf-8"))

    def exists(self, name: str) -> bool:
        return self._path(name).exists()

    def set(self, name: str, value: SecretValue) -> None:
        if not self._dir.exists():
            self._dir.mkdir(parents=True)
            acl.restrict_to_current_user(self._dir)
        elif not acl.is_reserved_to_current_user(self._dir):
            raise acl.AclError(f"{self._dir} n'est pas réservé au compte courant : coffre refusé")
        blob = dpapi.protect(_text(value).encode("utf-8"))
        target = self._path(name)
        fd, tmp = tempfile.mkstemp(dir=self._dir, prefix=".tmp-", suffix=".dpapi")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(blob)
                handle.flush()
                os.fsync(handle.fileno())
            acl.restrict_to_current_user(Path(tmp))  # droits explicites, sans dépendre de l'héritage
            Path(tmp).replace(target)
        finally:
            Path(tmp).unlink(missing_ok=True)

    def delete(self, name: str) -> None:
        self._path(name).unlink(missing_ok=True)


class ReadOnlySecretStore:
    """Vue en lecture d'un coffre ; chaque secret lu est signalé à ``on_read`` (par exemple le filtre des journaux)."""

    def __init__(self, inner: SecretStore, on_read: Callable[[SecretValue], None] | None = None) -> None:
        self._inner = inner
        self._on_read = on_read

    def get(self, name: str) -> SecretValue:
        value = self._inner.get(name)
        if self._on_read is not None:
            self._on_read(value)
        return value

    def exists(self, name: str) -> bool:
        return self._inner.exists(name)


def open_secret_store(kind: StoreKind | Literal["auto"], directory: Path) -> tuple[StoreKind, WritableSecretStore]:
    """Choisit le coffre : ``keyring`` s'il est utilisable sous ce compte, sinon fichiers DPAPI (ADR 0007, H-VAULT-01).
    Le choix est explicite dans la configuration du service une fois l'expérience S2 faite."""
    if kind == "keyring" or (kind == "auto" and KeyringSecretStore.usable()):
        return "keyring", KeyringSecretStore()
    return "dpapi-file", DpapiFileSecretStore(directory)
