"""Quarantaine PostgreSQL des sources (migration 0011, numéro provisoire) : côté collecte, rôle ``tia_sources``.

- Une réponse = une transaction : un contenu refusé annule tous les autres.
- La base décide : déclencheurs, contraintes et index uniques refusent ce que ``QuarantineStore`` refuse. Deux
  collecteurs qui écrivent la même référence sont départagés par l'index unique ; le perdant reçoit
  ``QuarantineConflictError`` et relit la chaîne.
- Sans référence externe, aucun index ne départage. Chaque réponse prend donc un verrou consultatif propre à sa source,
  tenu jusqu'à la validation, puis relit l'empreinte dans la même transaction : un contenu déjà connu de cette source
  est un conflit. La garantie vaut pour tout écrivain qui passe par ce magasin ; la table seule ne l'impose pas.
- ``recorded_at`` est l'horloge de la base, jamais celle de l'appelant. Une horloge du service en avance sur la base
  fait refuser la réponse (règle ``recorded_after_fetch``).
- Erreurs : PostgreSQL cite les valeurs dans ses détails. Aucune erreur de la base ne sort d'ici ; l'erreur typée porte
  le code SQLSTATE et le nom de la règle, et elle est levée hors du bloc ``except`` pour ne garder ni cause ni contexte.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import SQLAlchemyError

from traderia.core.contracts.enums import DataOrigin
from traderia.core.contracts.sources import SourceItem
from traderia.observability.logging import get_logger
from traderia.storage.db.streams import advisory_key

from .store import QuarantineConflictError, QuarantineRefusedError, QuarantineUnavailableError, check_storable

CONFLICT_STATES: Final = frozenset({"23505", "40001", "40P01"})  # unicité, sérialisation, interblocage
REFUSED_CLASSES: Final = frozenset({"22", "23"})  # donnée invalide, contrainte (et refus des déclencheurs de la 0011)
_RULE = re.compile(r"quarantaine : règle ([a-z_0-9]{1,40}) refusée")

_log = get_logger(__name__)

# chain_id : celui de la révision précédente ; si elle est inconnue, le déclencheur refuse la ligne
_INSERT = text(
    "INSERT INTO tia.source_items (item_id, chain_id, source_id, kind, data_origin, acquisition, availability_basis, "
    "fetched_at, published_at, available_at, revision, supersedes, vintage, external_ref, title, body, url, symbols, "
    "language, content_sha256, rights) VALUES (:item_id, "
    "coalesce((SELECT p.chain_id FROM tia.source_items AS p WHERE p.item_id = CAST(:supersedes AS uuid)), "
    "CAST(:item_id AS uuid)), :source_id, :kind, :data_origin, :acquisition, :availability_basis, :fetched_at, "
    ":published_at, :available_at, :revision, CAST(:supersedes AS uuid), :vintage, :external_ref, :title, :body, :url, "
    "CAST(:symbols AS text[]), :language, :content_sha256, CAST(:rights AS jsonb))"
)
_LATEST = text(
    "SELECT item_id, revision, data_origin, content_sha256 FROM tia.source_items "
    "WHERE source_id = :source_id AND external_ref = :external_ref ORDER BY revision DESC LIMIT 1"
)
_CONTAINS = text(
    "SELECT EXISTS (SELECT 1 FROM tia.source_items WHERE source_id = :source_id AND content_sha256 = :sha)"
)


_LOCK = text("SELECT pg_advisory_xact_lock(:k)")


@dataclass(frozen=True, slots=True)
class StoredHead:
    item_id: UUID
    revision: int
    data_origin: DataOrigin
    content_sha256: str


def typed_error(error: BaseException) -> QuarantineRefusedError | QuarantineUnavailableError:
    """Erreur de la base traduite sans rien en recopier, sauf le code SQLSTATE et un nom de règle reconnu."""
    orig = getattr(error, "orig", None)
    state = getattr(orig, "sqlstate", None)
    code = state if isinstance(state, str) and re.fullmatch(r"[0-9A-Z]{5}", state) else "inconnu"
    if code in CONFLICT_STATES:
        return QuarantineConflictError(f"un autre contenu occupe déjà cette place ({code}) : relire la chaîne")
    if code[:2] in REFUSED_CLASSES:
        primary = getattr(getattr(orig, "diag", None), "message_primary", None)
        rule = _RULE.fullmatch(primary) if isinstance(primary, str) else None
        detail = code if rule is None else f"{code}, règle {rule[1]}"
        return QuarantineRefusedError(f"la base refuse la réponse ({detail})")
    return QuarantineUnavailableError(f"quarantaine indisponible ({code}) : rien n'est tenu pour enregistré")


def row_of(item: SourceItem) -> dict[str, Any]:
    return {
        "item_id": item.item_id,
        "source_id": item.source_id,
        "kind": item.kind,
        "data_origin": item.data_origin.value,
        "acquisition": item.acquisition,
        "availability_basis": item.availability_basis,
        "fetched_at": item.fetched_at,
        "published_at": item.published_at,
        "available_at": item.available_at,
        "revision": item.revision,
        "supersedes": item.supersedes,
        "vintage": item.vintage,
        "external_ref": item.external_ref,
        "title": item.title,
        "body": item.body,
        "url": item.url,
        "symbols": list(item.symbols),
        "language": item.language,
        "content_sha256": item.content_sha256,
        "rights": item.rights.model_dump_json(),
    }


class PgQuarantineStore:
    """``QuarantineWriter`` sur ``tia.source_items``."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def put_batch(self, items: Sequence[SourceItem], recorded_at: datetime) -> None:
        """``recorded_at`` ne sert qu'au magasin en mémoire : ici, la base horodate."""
        del recorded_at
        for item in items:
            check_storable(item)
        rows = [row_of(item) for item in items]
        failure: QuarantineRefusedError | QuarantineUnavailableError | None = None
        try:
            # READ COMMITTED : la relecture qui suit le verrou voit ce que le collecteur précédent vient de valider
            connection = self._engine.connect().execution_options(isolation_level="READ COMMITTED")
            with connection, connection.begin():
                for source_id in sorted({row["source_id"] for row in rows}):
                    connection.execute(_LOCK, {"k": advisory_key("sources.dedup", source_id)})
                for row in rows:
                    # une révision sans référence n'est pas un doublon : la base la refuse (règle de succession)
                    unreferenced = row["external_ref"] is None and row["supersedes"] is None
                    if unreferenced and self._known(connection, row["source_id"], row["content_sha256"]):
                        raise QuarantineConflictError("contenu sans référence déjà enregistré pour cette source")
                    connection.execute(_INSERT, row)
        except QuarantineConflictError as conflict:  # la transaction est annulée : rien de la réponse n'est gardé
            failure = conflict
        except SQLAlchemyError as error:
            failure = typed_error(error)
        if failure is not None:
            _log.warning("quarantine.write_failed", error=type(failure).__name__, reason=str(failure), items=len(rows))
            raise failure

    @staticmethod
    def _known(connection: Connection, source_id: str, content_sha256: str) -> bool:
        return bool(connection.execute(_CONTAINS, {"source_id": source_id, "sha": content_sha256}).scalar_one())

    def latest_for(self, source_id: str, external_ref: str) -> StoredHead | None:
        rows = self._read(_LATEST, {"source_id": source_id, "external_ref": external_ref})
        if not rows:
            return None
        head = rows[0]
        return StoredHead(head.item_id, head.revision, DataOrigin(head.data_origin), head.content_sha256)

    def contains(self, source_id: str, content_sha256: str) -> bool:
        return bool(self._read(_CONTAINS, {"source_id": source_id, "sha": content_sha256})[0][0])

    def _read(self, statement: Any, parameters: dict[str, Any]) -> Sequence[Any]:
        failure: Exception | None = None
        rows: Sequence[Any] = ()
        try:
            with self._engine.connect() as connection:
                rows = connection.execute(statement, parameters).all()
        except SQLAlchemyError as error:
            failure = QuarantineUnavailableError(f"relecture impossible : {typed_error(error)}")
        if failure is not None:
            _log.warning("quarantine.read_failed", reason=str(failure))
            raise failure
        return rows
