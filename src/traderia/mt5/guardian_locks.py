"""Verrous du gardien vus par l'arrêt d'urgence (jalon 1.8.2) : met en œuvre ``traderia.control.kill_switch.LockPort``
avec les fichiers du pont, un jeu par compte. Aucune règle ici : le contrôle décide, le pont vérifie la signature."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from traderia.control.kill_switch import Lock, LockError
from traderia.core.contracts import LockFile, SignedEnvelope
from traderia.mt5.guardian_bridge import (
    GuardianFileError,
    GuardianFiles,
    forget_set_aside,
    read_lock_texts,
    read_set_aside,
    release_lock,
    write_lock,
)


@contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except GuardianFileError as error:
        raise LockError(str(error)) from error


class GuardianLocks:
    def __init__(self, files: Mapping[str, GuardianFiles], public_keys: Mapping[str, Ed25519PublicKey]) -> None:
        self._files = dict(files)
        self._keys = dict(public_keys)

    @property
    def accounts(self) -> tuple[str, ...]:
        return tuple(sorted(self._files))

    def _file(self, account_ref: str, lock: Lock) -> LockFile:
        return LockFile(
            login=self._files[account_ref].login,
            level=lock.level,
            since_utc=lock.since,
            origin=lock.origin,
            reason=lock.reason,
        )

    def read(self, account_ref: str) -> Lock | None:
        with _errors():
            found = read_lock_texts(self._files[account_ref])
        if found is None:
            return None
        lock, texts = found
        # les textes du disque, pour le journal de l'arrêt d'urgence : sans eux le verrou n'est jamais nommé (ADR 0051)
        raw = None if texts is None else (texts.origin_text, texts.since_text)
        return Lock(lock.level, lock.since_utc, lock.origin, lock.reason, texts=raw)

    def engage(self, account_ref: str, lock: Lock) -> None:
        with _errors():
            write_lock(self._files[account_ref], self._file(account_ref, lock))

    def set_aside(self, account_ref: str) -> tuple[tuple[str, Lock], ...]:
        with _errors():
            found = read_set_aside(self._files[account_ref])
        return tuple((token, Lock(lock.level, lock.since_utc, lock.origin, lock.reason)) for token, lock in found)

    def forget(self, account_ref: str, token: str) -> None:
        with _errors():
            forget_set_aside(self._files[account_ref], token)

    def release(
        self, account_ref: str, *, expected: Lock, remaining: Lock | None, authorization: SignedEnvelope
    ) -> None:
        with _errors():
            release_lock(
                self._files[account_ref],
                account_ref=account_ref,
                expected=self._file(account_ref, expected),
                remaining=self._file(account_ref, remaining) if remaining else None,
                authorization=authorization,
                public_keys=self._keys,
            )
