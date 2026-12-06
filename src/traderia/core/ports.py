"""Ports transverses : horloge et coffre-fort de secrets. Les implémentations vivent hors du noyau
(traderia.secrets pour le coffre-fort Windows) ; les versions de test sont ici."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Protocol


class Clock(Protocol):
    def now(self) -> datetime:
        """Heure courante en UTC (fuseau explicite)."""
        ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class FixedClock:
    """Horloge de test, avançable à la main."""

    def __init__(self, start: datetime) -> None:
        if start.tzinfo is None:
            raise ValueError("horloge de test : datetime UTC obligatoire")
        self._now = start

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> None:

        self._now = self._now + timedelta(seconds=seconds)


class SecretValue:
    """Secret enveloppé : jamais affiché par repr, str, format ou les journaux. reveal() est explicite."""

    __slots__ = ("_value",)

    def __init__(self, value: str | bytes) -> None:
        self._value = value

    def reveal(self) -> str | bytes:
        return self._value

    def __repr__(self) -> str:
        return "SecretValue(****)"

    __str__ = __repr__

    def __format__(self, spec: str) -> str:
        return "****"

    def __reduce__(self) -> tuple[object, ...]:
        raise TypeError("un secret ne se sérialise pas")


class SecretStore(Protocol):
    """Lecture seule pour les services. L'écriture passe par la CLI d'administration, saisie au clavier."""

    def get(self, name: str) -> SecretValue: ...

    def exists(self, name: str) -> bool: ...


class InMemorySecretStore:
    """Pour les tests uniquement."""

    def __init__(self, values: dict[str, str | bytes] | None = None) -> None:
        self._values = {k: SecretValue(v) for k, v in (values or {}).items()}

    def get(self, name: str) -> SecretValue:
        if name not in self._values:
            raise KeyError(f"secret absent : {name}")
        return self._values[name]

    def exists(self, name: str) -> bool:
        return name in self._values
