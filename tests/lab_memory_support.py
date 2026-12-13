"""Mémoire du laboratoire simulée pour le jalon 3.3 (jalon 2.5, incrément 5) : connaissances et régimes lus par
``LabReadPort``, sans fuite temporelle.

**Données fictives, provenance ``SIMULATED`` seulement.** Chaque connaissance porte l'étiquette ``simulated-fixture`` et
aucune n'affirme quoi que ce soit sur un marché (``TECHNICAL`` ou ``SYNTHETIC``, jamais ``MARKET``) ; tout régime est
``EXPERIMENTAL``. Rien ici ne fonde une décision, une conclusion de marché ni une qualification.

Usage : ``memory = simulated_memory()`` puis ``memory.reader(now)`` rend un ``InMemoryLabReader`` dont l'horloge est
``now``. ``memory.start`` et ``memory.end`` bornent la période. Les cas délicats sont nommés dans ``MOMENTS``.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from tests.lab_backtest_support import MONDAY, SIM_SYMBOL
from traderia.core.contracts import Bar, DataOrigin
from traderia.core.contracts.lab import KnowledgeEntry, RegimeState
from traderia.core.ports import FixedClock, InMemoryLabReader
from traderia.lab.data import generate_bars
from traderia.lab.data.simulated import SimulationParameters, VolatilityRegime

H1: Final = timedelta(hours=1)
DAY: Final = timedelta(days=1)
WINDOW: Final = 24
"""Barres horaires closes lues par chaque état de régime."""
PUBLICATION_DELAY: Final = timedelta(seconds=30)
VALIDITY: Final = timedelta(hours=8)
EVERY: Final = 4
"""Un état toutes les quatre barres."""
FIXTURE_TAG: Final = "simulated-fixture"
_NAMESPACE: Final = uuid.UUID("0d5c8a0e-6a53-5c43-8a55-0f4f5a1e2b77")

MOMENTS: Final = {
    "first_hypothesis": MONDAY + 1 * DAY,
    "hypothesis_supported": MONDAY + 4 * DAY,
    "hypothesis_decayed": MONDAY + 9 * DAY,
    "refuted": MONDAY + 5 * DAY,
    # Révision datée du 3e jour, enregistrée le 7e : invisible entre les deux.
    "backdated_updated": MONDAY + 3 * DAY,
    "backdated_recorded": MONDAY + 7 * DAY,
    # Transaction lente : enregistrée le 6e jour, visible deux heures plus tard.
    "slow_recorded": MONDAY + 6 * DAY,
    "slow_visible": MONDAY + 6 * DAY + 2 * H1,
}


def fixture_id(name: str) -> uuid.UUID:
    """Identifiant stable d'un élément de la fixture."""
    return uuid.uuid5(_NAMESPACE, name)


@dataclass(frozen=True, slots=True)
class Published[T]:
    item: T
    recorded_at: datetime
    visible_from: datetime


@dataclass(frozen=True, slots=True)
class LabMemory:
    knowledge: tuple[Published[KnowledgeEntry], ...]
    regimes: tuple[Published[RegimeState], ...]
    start: datetime
    end: datetime

    def reader(self, now: datetime) -> InMemoryLabReader:
        """Lecteur dont l'heure de la base est ``now``. Tout est chargé, y compris ce qui est postérieur : c'est au
        port de ne pas le rendre."""
        reader = InMemoryLabReader(clock=FixedClock(now))
        for k in self.knowledge:
            reader.add_knowledge(k.item, k.recorded_at, visible_from=k.visible_from)
        for r in self.regimes:
            reader.add_regime(r.item, r.recorded_at, visible_from=r.visible_from)
        return reader


def simulated_bars(seed: int = 5, count: int = 300) -> list[Bar]:
    """Barres horaires fictives : deux volatilités, fermeture de fin de semaine."""
    return generate_bars(
        SimulationParameters(
            symbol=SIM_SYMBOL,
            timeframe="H1",
            start=MONDAY,
            bars=count,
            initial_price=Decimal("1.10000"),
            digits=5,
            spread_points=12,
            regimes=(
                VolatilityRegime(label="calm", annual_volatility=0.05, mean_duration_bars=60),
                VolatilityRegime(label="agitated", annual_volatility=0.20, mean_duration_bars=60),
            ),
        ),
        seed=seed,
    )


def _regime(bars: Sequence[Bar], model_trained_until: datetime) -> Published[RegimeState]:
    """État publié à la clôture de ``bars[-1]``, d'après ces seules barres."""
    as_of = bars[-1].open_time_utc + H1
    window = bars[-WINDOW:]
    common: dict[str, Any] = {
        "state_id": fixture_id(f"regime:{as_of.isoformat()}"),
        "scope": "SYMBOL",
        "symbol": SIM_SYMBOL,
        "timeframe": "H1",
        "as_of": as_of,
        "available_at": as_of + PUBLICATION_DELAY,
        "valid_until": as_of + VALIDITY,
        "model_trained_until": model_trained_until,
        "observations": len(window),
        "model_id": "simulated-range-regime",
        "model_version": "1.0.0",
        "validation": "EXPERIMENTAL",
        "input_origins": (DataOrigin.SIMULATED,),
        "data_origin": DataOrigin.SIMULATED,
    }
    if len(window) < WINDOW:
        state: dict[str, Any] = {"status": "INSUFFICIENT_DATA", "reason": f"{len(window)} barres sur {WINDOW}"}
    else:
        width = float(sum((b.high - b.low) / b.close for b in window) / WINDOW)
        state = {
            "status": "ESTIMATED",
            "regime": "agitated" if width > 0.0009 else "calm",
            "confidence": 0.6,  # valeur fictive, non calibrée
            "dimensions": {"average_range": width},
        }
    published = as_of + PUBLICATION_DELAY
    return Published(RegimeState.model_validate({**common, **state}), published, published)


def _knowledge(
    name: str,
    revision: int,
    status: str,
    updated_at: datetime,
    *,
    created_at: datetime | None = None,
    recorded_at: datetime | None = None,
    visible_from: datetime | None = None,
    claim: str = "TECHNICAL",
    tag: str = "breakout",
) -> Published[KnowledgeEntry]:
    established = status != "HYPOTHESIS"
    recorded = recorded_at or updated_at
    entry = KnowledgeEntry.model_validate(
        {
            "knowledge_id": fixture_id(f"knowledge:{name}"),
            "revision": revision,
            "statement": f"Connaissance fictive « {name} », révision {revision} : simulée, sans valeur de marché.",
            "status": status,
            "claim": claim,
            "hypothesis_origin": "DATA",
            "confidence": 0.5,
            "scope": f"{SIM_SYMBOL} H1, données simulées",
            "tags": (FIXTURE_TAG, tag),
            "evidence_experiment_ids": (fixture_id(f"experiment:{name}"),) if established else (),
            "data_origins": (DataOrigin.SIMULATED,),
            "evidence_data_until": updated_at - H1 if established else None,
            "created_at": created_at or updated_at,
            "updated_at": updated_at,
            "updated_by": "LAB_AGENT",
        }
    )
    return Published(entry, recorded, visible_from or recorded)


def simulated_memory(bars: Sequence[Bar] | None = None) -> LabMemory:
    """La mémoire complète. ``bars`` permet de remplacer la série (tests de fuite) : un état ne dépend que des barres
    closes à son ``as_of``."""
    series = list(simulated_bars() if bars is None else bars)
    trained = series[0].open_time_utc - 30 * DAY
    m = MOMENTS
    born = m["first_hypothesis"]
    knowledge = (
        _knowledge("trend", 1, "HYPOTHESIS", born),
        _knowledge("trend", 2, "SUPPORTED", m["hypothesis_supported"], created_at=born),
        _knowledge("trend", 3, "DECAYED", m["hypothesis_decayed"], created_at=born),
        _knowledge("reversal", 1, "REFUTED", m["refuted"], tag="mean-reversion"),
        _knowledge("backdated", 1, "SUPPORTED", m["backdated_updated"], recorded_at=m["backdated_recorded"]),
        _knowledge("slow", 1, "HYPOTHESIS", m["slow_recorded"], visible_from=m["slow_visible"], claim="SYNTHETIC"),
    )
    regimes = tuple(_regime(series[:n], trained) for n in range(EVERY, len(series) + 1, EVERY))
    return LabMemory(knowledge, regimes, series[0].open_time_utc, series[-1].open_time_utc + H1)
