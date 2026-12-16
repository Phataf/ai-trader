"""Tri commun des lectures avant les contextes de risque et de conformité (jalon 1.7).

Une lecture absente, périmée, d'un autre compte, d'un autre symbole ou d'une autre provenance est écartée, avec un code.
Les règles ne font pas ce tri : elles jugeraient une pièce étrangère comme si elle était la bonne.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from traderia.core.contracts import AccountSnapshot, SymbolSpec, Tick, TradeIntent


def check_bounds(owner: object, bounds: tuple[tuple[str, int, int], ...]) -> None:
    for name, low, high in bounds:
        if not low <= getattr(owner, name) <= high:
            raise ValueError(f"{name} hors bornes [{low}, {high}]")


@dataclass(frozen=True, slots=True, kw_only=True)
class AssemblyLimits:
    """Âges admis des lectures, donnés par la configuration : aucun n'a de valeur par défaut. L'âge du prix est déjà
    jugé par le Risk Engine (``risk.data.price``)."""

    account_max_age_seconds: int
    spec_max_age_seconds: int
    clock_skew_seconds: int

    def __post_init__(self) -> None:
        check_bounds(
            self,
            (
                ("account_max_age_seconds", 1, 60),
                ("spec_max_age_seconds", 1, 86_400),
                ("clock_skew_seconds", 0, 10),
            ),
        )

    def recent(self, at: datetime, now: datetime, max_age_seconds: int) -> bool:
        return -timedelta(seconds=self.clock_skew_seconds) <= now - at <= timedelta(seconds=max_age_seconds)


def spec_refusal(intent: TradeIntent, spec: SymbolSpec | None, now: datetime, limits: AssemblyLimits) -> str | None:
    if spec is None:
        return "MISSING"
    if (spec.account_ref, spec.symbol, spec.data_origin) != (intent.account_ref, intent.symbol, intent.data_origin):
        return "FOREIGN"
    return None if limits.recent(spec.captured_at, now, limits.spec_max_age_seconds) else "STALE"


def tick_refusal(intent: TradeIntent, tick: Tick | None) -> str | None:
    if tick is None:
        return "MISSING"
    same = (tick.account_ref, tick.symbol, tick.data_origin) == (intent.account_ref, intent.symbol, intent.data_origin)
    return None if same else "FOREIGN"


def account_refusal(
    intent: TradeIntent, account_ref: str, account: AccountSnapshot | None, now: datetime, limits: AssemblyLimits
) -> str | None:
    """``account_ref`` : compte attendu, celui de l'intention ou un autre compte actif."""
    if account is None:
        return "MISSING"
    if (account.account_ref, account.mode, account.data_origin) != (account_ref, intent.mode, intent.data_origin):
        return "FOREIGN"
    if not limits.recent(account.captured_at, now, limits.account_max_age_seconds):
        return "STALE"
    return "BLOCKED" if account.blocking_reasons else None
