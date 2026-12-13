"""Lecture PostgreSQL de la quarantaine selon les droits (``SourceReadPort``, migration 0011, numéro provisoire).

Même résultat que ``QuarantineReader``. Visible à ``t`` : ``recorded_at <= t``, marque ``visible_from <= t`` et
``available_at <= t`` ; dernière révision de chaque chaîne. Même preuve que ``PgLabReader`` : une transaction courte
prend ``roles.SOURCES_COMMIT_FENCE`` en exclusif et relève l'heure ``L`` ; la lecture suit dans une nouvelle transaction
``READ COMMITTED``, et seul ``t <= L - VISIBILITY_MARGIN`` est servi. Un seul contenu enregistré sans marque, quelle que
soit sa source, fait refuser toute la lecture.

SQL n'impose pas les droits d'usage : le rôle de lecture peut lire tous les corps. Ce module est donc le contrôle :
l'appelant nomme ses usages, et un contenu dont les droits à la collecte ou les droits actuels ne les couvrent pas est
retenu, seul son identifiant sort. Un contenu servi reste marqué non fiable.

Aucune erreur de la base ni de validation ne sort d'ici : toutes deux peuvent citer un contenu.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Final

from pydantic import ValidationError
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from traderia.core.contracts.sources import LicenceRights, SourceItem, SourceKind, SourceUse
from traderia.core.ports import VISIBILITY_MARGIN, LiveReadTooRecentError, SourceRead, SourceReadUnavailableError
from traderia.observability.logging import get_logger
from traderia.storage.db import roles as r

from .read import serve
from .rights import RightsPolicy

_log = get_logger(__name__)

ITEM_COLUMNS: Final = (
    "item_id",
    "source_id",
    "kind",
    "data_origin",
    "acquisition",
    "fetched_at",
    "published_at",
    "available_at",
    "availability_basis",
    "revision",
    "supersedes",
    "vintage",
    "external_ref",
    "title",
    "body",
    "url",
    "symbols",
    "language",
    "content_sha256",
)
_TIMES: Final = ("fetched_at", "published_at", "available_at")
_VISIBLE = text(
    f"SELECT DISTINCT ON (s.chain_id) {', '.join('s.' + c for c in ITEM_COLUMNS)}, CAST(s.rights AS text) AS rights "  # noqa: S608 - constantes
    "FROM tia.source_items AS s JOIN tia.source_item_visibility AS v ON v.item_id = s.item_id "
    "WHERE s.recorded_at <= :t AND v.visible_from <= :t AND s.available_at <= :t "
    "AND (CAST(:kind AS text) IS NULL OR s.kind = :kind) "
    "AND (CAST(:source_id AS text) IS NULL OR s.source_id = :source_id) "
    "ORDER BY s.chain_id, s.revision DESC"
)
_UNMARKED = text(
    "SELECT count(*) FROM tia.source_items AS s WHERE s.recorded_at <= :t AND NOT EXISTS "
    "(SELECT 1 FROM tia.source_item_visibility AS v WHERE v.item_id = s.item_id)"
)


def item_of(row: Any) -> SourceItem:
    fields: dict[str, Any] = {name: getattr(row, name) for name in ITEM_COLUMNS}
    for name in _TIMES:
        if fields[name] is not None:
            fields[name] = fields[name].astimezone(UTC)
    fields["symbols"] = tuple(fields["symbols"])
    return SourceItem(**fields, rights=LicenceRights.model_validate_json(row.rights))


class PgQuarantineReader:
    """``SourceReadPort`` sur ``tia.source_items`` ; chaque lecture rend toutes les chaînes visibles du filtre."""

    def __init__(self, engine: Engine, policy: RightsPolicy) -> None:
        self._engine = engine
        self._policy = policy

    def visible_items(
        self,
        instant: datetime,
        *,
        uses: frozenset[SourceUse],
        kind: SourceKind | None = None,
        source_id: str | None = None,
    ) -> SourceRead:
        if not uses:
            raise ValueError("au moins un usage")
        if instant.tzinfo is None:
            raise ValueError("lecture des sources : instant UTC à fuseau explicite obligatoire")
        fenced = self._fence()
        if instant > fenced - VISIBILITY_MARGIN:
            raise LiveReadTooRecentError(
                f"lecture des sources à {instant.isoformat()} refusée : moins de {VISIBILITY_MARGIN} avant l'heure "
                f"de la base ({fenced.isoformat()})"
            )
        items = self._visible(instant, kind, source_id)
        return serve(sorted(items, key=lambda i: (i.available_at, str(i.item_id))), uses, self._policy)

    def _fence(self) -> datetime:
        fence_class, fence_key = r.SOURCES_COMMIT_FENCE
        fenced: datetime | None = None
        try:
            with self._engine.connect() as connection, connection.begin():
                connection.execute(text(f"SET LOCAL lock_timeout = '{r.SOURCES_FENCE_LOCK_TIMEOUT}'"))
                fenced = connection.execute(
                    text("SELECT pg_advisory_xact_lock(:c, :k), clock_timestamp() AS now"),
                    {"c": fence_class, "k": fence_key},
                ).one()[1]
        except SQLAlchemyError:
            fenced = None
        if fenced is None:
            raise _unavailable("fence")
        return fenced

    def _visible(self, instant: datetime, kind: SourceKind | None, source_id: str | None) -> Sequence[SourceItem]:
        items: list[SourceItem] | None = None
        unmarked = 0
        try:
            # nouvelle transaction, donc instantané pris après la barrière
            connection = self._engine.connect().execution_options(isolation_level="READ COMMITTED")
            with connection, connection.begin():
                rows = connection.execute(_VISIBLE, {"t": instant, "kind": kind, "source_id": source_id}).all()
                unmarked = connection.execute(_UNMARKED, {"t": instant}).scalar_one()
            items = [item_of(row) for row in rows]
        except (SQLAlchemyError, ValidationError):
            items = None
        if items is None:
            raise _unavailable("read")
        if unmarked:  # impossible sans déclencheur désactivé : la visibilité du reste n'est plus prouvée non plus
            _log.error("source_read.unmarked_rows", count=unmarked, instant=instant.isoformat())
            raise _unavailable("visibility")
        return items


def _unavailable(step: str) -> SourceReadUnavailableError:
    _log.warning("source_read.unavailable", step=step)
    return SourceReadUnavailableError(f"lecture des sources impossible à prouver complète ({step}) : rien n'est rendu")
