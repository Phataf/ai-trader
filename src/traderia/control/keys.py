"""Trousseau des clés HMAC des commandes signées (ADR 0005 et 0023) : rotation par ``key_id`` avec recouvrement.

Les clés vivent dans le coffre-fort sous ``hmac.<key_id>`` (texte base64, 32 octets au moins). La configuration
(``config/control/hmac_keys.yaml``) ne contient que des identifiants : la clé active, qui signe, et les clés acceptées
en vérification. Rotation : 1) déposer la nouvelle clé dans les coffres du contrôle et de la passerelle ; 2) l'ajouter
aux clés acceptées ; 3) la rendre active ; 4) retirer l'ancienne après le recouvrement (au plus la durée de vie d'une
commande). Une clé retirée ne vérifie plus rien.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Iterable, Mapping
from typing import Annotated

from pydantic import Field, model_validator

from traderia.core.contracts.base import ContractModel, KeyId
from traderia.core.ports import SecretStore
from traderia.core.signing import MIN_HMAC_KEY_BYTES, SignatureError, hmac_sign, hmac_verify


class HmacKeyConfig(ContractModel):
    active_key_id: KeyId
    accepted_key_ids: Annotated[tuple[KeyId, ...], Field(min_length=1, max_length=3)]

    @model_validator(mode="after")
    def _coherence(self) -> HmacKeyConfig:
        if self.active_key_id not in self.accepted_key_ids:
            raise ValueError("la clé active fait partie des clés acceptées")
        if len(set(self.accepted_key_ids)) != len(self.accepted_key_ids):
            raise ValueError("clés acceptées en double")
        return self


def secret_name(key_id: str) -> str:
    return f"hmac.{key_id}"


def decode_key(text: str) -> bytes:
    try:
        key = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise SignatureError("clé HMAC illisible dans le coffre (base64 attendu)") from exc
    if len(key) < MIN_HMAC_KEY_BYTES:
        raise SignatureError(f"clé HMAC trop courte ({MIN_HMAC_KEY_BYTES} octets minimum)")
    return key


class HmacKeyRing:
    def __init__(self, active_key_id: str, keys: Mapping[str, bytes]) -> None:
        if active_key_id not in keys:
            raise SignatureError("clé active absente du trousseau")
        self._active = active_key_id
        self._keys = dict(keys)

    @classmethod
    def from_store(cls, config: HmacKeyConfig, store: SecretStore) -> HmacKeyRing:
        keys: dict[str, bytes] = {}
        for key_id in config.accepted_key_ids:
            raw = store.get(secret_name(key_id)).reveal()
            keys[key_id] = decode_key(raw.decode("ascii") if isinstance(raw, bytes) else raw)
        return cls(config.active_key_id, keys)

    @property
    def active_key_id(self) -> str:
        return self._active

    @property
    def accepted_key_ids(self) -> Iterable[str]:
        return tuple(self._keys)

    def sign[M: ContractModel](self, model: M) -> M:
        if getattr(model, "key_id", None) != self._active:
            raise SignatureError("une commande se signe avec la clé active du trousseau")
        return hmac_sign(model, self._keys[self._active])

    def verify(self, model: ContractModel) -> None:
        hmac_verify(model, self._keys)
