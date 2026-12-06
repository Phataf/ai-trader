"""Ports transverses : horloge et coffre-fort de secrets. Les implémentations vivent hors du noyau
(``traderia.vault`` pour le coffre-fort Windows) ; les versions de test et la restriction par service sont ici."""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Final, Protocol

SECRET_NAME_PATTERN: Final = re.compile(r"^[a-z0-9][a-z0-9.\-]{2,80}$")
"""Nom d'une entrée du coffre-fort : ``<portée>.<nom>``, par exemple ``xm-demo-a.password``, ``hmac.order-2026-12``."""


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


class ClockRegressionError(RuntimeError):
    """L'horloge système a reculé au-delà de la tolérance : les délais (24 h avant une hausse de risque, validité des
    documents) ne peuvent plus être comptés de façon sûre. Les registres refusent alors toute écriture."""


class CheckedClock:
    """Horloge monotone : rend l'heure de ``inner`` sans jamais reculer. Un recul inférieur à la tolérance (correction
    NTP) rend la dernière heure servie ; un recul plus grand, ou une heure antérieure au plancher persistant (dernier
    horodatage des registres après un redémarrage), lève ``ClockRegressionError`` (ADR 0023)."""

    def __init__(self, inner: Clock, *, max_backward_seconds: float = 2.0, floor: datetime | None = None) -> None:
        if floor is not None and floor.tzinfo is None:
            raise ValueError("plancher d'horloge : datetime UTC obligatoire")
        self._inner = inner
        self._tolerance = timedelta(seconds=max_backward_seconds)
        self._last = floor

    def now(self) -> datetime:
        current = self._inner.now()
        if current.tzinfo is None:
            raise ClockRegressionError("horloge sans fuseau")
        last = self._last
        if last is not None and current < last:
            if last - current > self._tolerance:
                raise ClockRegressionError("l'horloge système a reculé au-delà de la tolérance")
            return last
        self._last = current
        return current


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


class SecretAccessDeniedError(PermissionError):
    """Un service a demandé un secret hors de sa portée."""


def check_secret_name(name: str) -> str:
    if not SECRET_NAME_PATTERN.fullmatch(name):
        raise ValueError("nom de secret invalide")
    return name


class SecretStore(Protocol):
    """Lecture seule pour les services. L'écriture passe par la CLI d'administration, saisie au clavier."""

    def get(self, name: str) -> SecretValue: ...

    def exists(self, name: str) -> bool: ...


class ScopedSecretStore:
    """Restreint un coffre-fort aux préfixes d'un service : le connecteur d'un compte ne lit que ``<compte>.*``, le
    contrôle que ``hmac.*`` et ``gate.*``, etc. Seconde barrière derrière la séparation DPAPI par compte de service
    (ADR 0007) : une erreur de configuration ou de code ne suffit pas à lire le secret d'un autre service."""

    def __init__(self, inner: SecretStore, service: str, allowed_prefixes: Iterable[str]) -> None:
        prefixes = tuple(allowed_prefixes)
        if not prefixes or any(not p or not p.endswith(".") for p in prefixes):
            raise ValueError("préfixes de secrets non vides et terminés par un point")
        self._inner = inner
        self._service = service
        self._prefixes = prefixes

    def _check(self, name: str) -> None:
        check_secret_name(name)
        if not name.startswith(self._prefixes):
            raise SecretAccessDeniedError(f"service {self._service} : secret hors de sa portée")

    def get(self, name: str) -> SecretValue:
        self._check(name)
        return self._inner.get(name)

    def exists(self, name: str) -> bool:
        self._check(name)
        return self._inner.exists(name)


class InMemorySecretStore:
    """Pour les tests uniquement."""

    def __init__(self, values: dict[str, str | bytes] | None = None) -> None:
        self._values = {check_secret_name(k): SecretValue(v) for k, v in (values or {}).items()}

    def get(self, name: str) -> SecretValue:
        if name not in self._values:
            raise KeyError("secret absent")
        return self._values[name]

    def exists(self, name: str) -> bool:
        return name in self._values
