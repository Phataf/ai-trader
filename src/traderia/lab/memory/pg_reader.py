"""Lecture PostgreSQL de la mémoire et des régimes du laboratoire (``LabReadPort``, option C, migration 0006).

Règle à trois termes : une révision ou un état est rendu à ``t`` si ``recorded_at <= t``, si sa marque de visibilité
existe avec ``visible_from <= t`` et si son contrat l'autorise à ``t`` (``usable_at``).

Preuve de visibilité (docs/lab/registre-schema-0006.md) : avant chaque lecture, une transaction courte prend en
exclusif le verrou consultatif ``roles.LAB_COMMIT_FENCE`` et relève l'heure de la base ``L`` pendant qu'elle le tient.
Un écrivain prend ce verrou en partage avant d'horodater sa marque et ne le libère qu'une fois sa validation visible.
Donc toute marque ``visible_from <= L`` appartient à une transaction déjà visible, et la lecture, faite ensuite dans
une nouvelle transaction ``READ COMMITTED`` (instantané pris après la barrière), la voit. Un instant ``t`` n'est servi
que si ``t <= L - VISIBILITY_MARGIN`` ; la marge est une protection complémentaire contre un recul de l'horloge
(H-LAB-VIS-01), pas la preuve. Barrière non obtenue dans ``LAB_FENCE_LOCK_TIMEOUT`` : ``LabReadUnavailableError``.

Le rôle de connexion (``tia_agent`` pour l'AI Trader, ``tia_lab`` pour le laboratoire) n'a besoin que de la lecture.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Final
from uuid import UUID

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

from traderia.core.contracts.enums import AssetClass, StrategyHorizon
from traderia.core.contracts.lab import Claim, KnowledgeEntry, RegimeScope, RegimeState, knowledge_as_of
from traderia.core.contracts.market import Timeframe
from traderia.core.ports import VISIBILITY_MARGIN, LabReadUnavailableError, LiveReadTooRecentError
from traderia.observability.logging import get_logger
from traderia.storage.db import roles as r

LOCK_NOT_AVAILABLE: Final = "55P03"
QUERY_CANCELED: Final = "57014"

_log = get_logger(__name__)

_KNOWLEDGE = text(
    "SELECT k.payload FROM lab.knowledge_revisions AS k "
    "JOIN lab.knowledge_visibility AS v USING (knowledge_id, revision) "
    "WHERE k.recorded_at <= :t AND v.visible_from <= :t"
)
_REGIMES = text(
    "SELECT s.payload FROM lab.regime_states AS s JOIN lab.regime_visibility AS v USING (state_id) "
    "WHERE s.recorded_at <= :t AND v.visible_from <= :t AND s.scope = :scope AND s.timeframe = :timeframe"
)
_UNMARKED = text(
    "SELECT (SELECT count(*) FROM lab.knowledge_revisions AS k WHERE k.recorded_at <= :t AND NOT EXISTS "
    "(SELECT 1 FROM lab.knowledge_visibility AS v WHERE (v.knowledge_id, v.revision) = (k.knowledge_id, k.revision)))"
    " + (SELECT count(*) FROM lab.regime_states AS s WHERE s.recorded_at <= :t AND NOT EXISTS "
    "(SELECT 1 FROM lab.regime_visibility AS v WHERE v.state_id = s.state_id))"
)


class PgLabReader:
    """``LabReadPort`` sur le schéma ``lab``. Chaque lecture : barrière de validation, refus en direct, lecture."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def fence(self) -> datetime:
        """Barrière de validation dans sa propre transaction courte : rend l'heure de la base ``L`` relevée sous le
        verrou exclusif. Les écrivains n'attendent que la durée de cette transaction."""
        fence_class, fence_key = r.LAB_COMMIT_FENCE
        try:
            with self._engine.connect() as connection, connection.begin():
                connection.execute(text(f"SET LOCAL lock_timeout = '{r.LAB_FENCE_LOCK_TIMEOUT}'"))
                row = connection.execute(
                    text("SELECT pg_advisory_xact_lock(:c, :k), clock_timestamp() AS now"),
                    {"c": fence_class, "k": fence_key},
                ).one()
        except DBAPIError as error:
            if getattr(error.orig, "sqlstate", None) in (LOCK_NOT_AVAILABLE, QUERY_CANCELED):
                _log.warning("lab_read.fence_unavailable", timeout=r.LAB_FENCE_LOCK_TIMEOUT)
                raise LabReadUnavailableError(
                    f"barrière de validation non obtenue en {r.LAB_FENCE_LOCK_TIMEOUT} : lecture refusée"
                ) from error
            raise
        fenced: datetime = row.now
        return fenced

    def _read(self, instant: datetime) -> Connection:
        if instant.tzinfo is None:
            raise ValueError("lecture du laboratoire : instant UTC à fuseau explicite obligatoire")
        fenced = self.fence()
        if instant > fenced - VISIBILITY_MARGIN:
            raise LiveReadTooRecentError(
                f"lecture du laboratoire à {instant.isoformat()} refusée : moins de {VISIBILITY_MARGIN} avant l'heure "
                f"de la base ({fenced.isoformat()})"
            )
        # nouvelle transaction, donc instantané pris après la barrière ; jamais REPEATABLE READ ouvert avant elle
        return self._engine.connect().execution_options(isolation_level="READ COMMITTED")

    def _signal_unmarked(self, connection: Connection, instant: datetime) -> None:
        unmarked = connection.execute(_UNMARKED, {"t": instant}).scalar_one()
        if unmarked:  # impossible sans déclencheur désactivé : invisible, et signalé
            _log.error("lab_read.unmarked_rows", count=unmarked, instant=instant.isoformat())

    def knowledge_as_of(
        self,
        instant: datetime,
        *,
        claims: frozenset[Claim] | None = None,
        tags: frozenset[str] | None = None,
    ) -> Mapping[UUID, KnowledgeEntry]:
        with self._read(instant) as connection, connection.begin():
            rows = connection.execute(_KNOWLEDGE, {"t": instant}).scalars().all()
            self._signal_unmarked(connection, instant)
        latest = knowledge_as_of((KnowledgeEntry.model_validate_json(row) for row in rows), instant)
        return {
            k: e
            for k, e in latest.items()
            if (claims is None or e.claim in claims) and (tags is None or tags & set(e.tags))
        }

    def regime_states(
        self,
        instant: datetime,
        *,
        scope: RegimeScope,
        timeframe: Timeframe,
        symbol: str | None = None,
        asset_class: AssetClass | None = None,
        universe: str | None = None,
        horizon: StrategyHorizon | None = None,
    ) -> tuple[RegimeState, ...]:
        with self._read(instant) as connection, connection.begin():
            rows = connection.execute(_REGIMES, {"t": instant, "scope": scope, "timeframe": timeframe}).scalars().all()
            self._signal_unmarked(connection, instant)
        found = [
            s
            for s in (RegimeState.model_validate_json(row) for row in rows)
            if s.symbol == symbol
            and s.asset_class == asset_class
            and s.universe == universe
            and (horizon is None or s.horizon == horizon)
            and s.usable_at(instant)
        ]
        return tuple(sorted(found, key=lambda s: s.available_at, reverse=True))
