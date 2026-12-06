"""Source de vérité des registres à partir du jalon 1.2 (ADR 0033, §3) : PostgreSQL, sans aucun repli.

Un service ouvre un registre (mandats, budgets globaux, consommation du budget de perte, audit des services) par
``open_source_of_truth`` et jamais par un chemin de fichier. Règles, toutes en échec fermé :

- PostgreSQL indisponible : ``SourceOfTruthUnavailableError`` ; **aucun repli** vers un registre fichier, ancien ou
  vide ;
- journal fichier du 1.1 encore présent sans preuve de migration (migration jamais faite ou interrompue) :
  ``MigrationIncompleteError`` ;
- journal fichier différent de celui qui a été importé (ancien registre restauré, enregistrement final de migration
  retiré, marqueur supprimé puis fichier remplacé) : ``LegacyRegistryError`` ; le fichier n'est jamais lu comme
  registre ;
- journal fichier marqué migré alors que PostgreSQL n'a aucune preuve (base restaurée d'avant la migration) :
  ``LegacyRegistryError`` ;
- flux PostgreSQL qui ne contient plus la tête importée (restauration antérieure à la migration, réécriture) :
  ``SourceOfTruthIntegrityError``.

Une base restaurée d'avant la migration **et** un fichier du 1.1 disparu ne se voient pas localement : seuls les
points de contrôle signés des dépôts indépendants (``migration:<table>:<flux>`` et ``pg:<table>:<flux>``) le
détectent, au démarrage (``storage.db.backup.verify_database``) ; toute anomalie bloque les nouvelles prises de risque.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from sqlalchemy import Engine
from sqlalchemy.exc import DBAPIError

from traderia.storage.chained_log import ChainedLog, ChainIntegrityError, MigratedLogError, check_checkpoint
from traderia.storage.db.streams import MigrationProof, PgChainedStream, read_migration_proof


@dataclass(frozen=True, slots=True)
class Category:
    name: str
    table: str
    stream: str


CATEGORIES: Final[dict[str, Category]] = {
    c.name: c
    for c in (
        Category("mandates", "document_registry", "control.mandates"),
        Category("global-budgets", "document_registry", "control.global-budgets"),
        Category("loss-budget", "loss_budget_journal", "control.loss-budget"),
        Category("audit", "audit_events", "services.audit"),
    )
}


class SourceOfTruthError(Exception):
    """Le registre ne peut pas être ouvert sans risque : le service ne démarre pas (aucune prise de risque)."""


class SourceOfTruthUnavailableError(SourceOfTruthError):
    pass


class MigrationIncompleteError(SourceOfTruthError):
    pass


class LegacyRegistryError(SourceOfTruthError):
    pass


class SourceOfTruthIntegrityError(SourceOfTruthError):
    pass


def category(name: str) -> Category:
    try:
        return CATEGORIES[name]
    except KeyError as exc:
        raise SourceOfTruthError(f"catégorie de registre inconnue : {name}") from exc


def _legacy_migrated(legacy: Path) -> bool:
    """Le journal du 1.1 porte-t-il une trace de migration (marqueur ou enregistrement final) ?"""
    log = ChainedLog(legacy)
    if log.migrated_marker.exists():
        return True
    try:
        log.read()
    except MigratedLogError:
        return True
    except ChainIntegrityError as exc:
        raise LegacyRegistryError(f"{legacy.name} : journal du 1.1 altéré ({exc})") from exc
    return False


def _check_legacy(legacy: Path, proof: MigrationProof | None, name: str) -> None:
    if not legacy.exists():
        return  # fichier archivé ou retiré : la preuve PostgreSQL et les points de contrôle font foi
    if proof is not None:
        if hashlib.sha256(legacy.read_bytes()).hexdigest() != proof.source_sha256:
            raise LegacyRegistryError(
                f"{name} : {legacy.name} diffère du fichier importé le {proof.migrated_at:%Y-%m-%d} "
                "(ancien registre restauré ou modifié) : il n'est jamais utilisé"
            )
        return
    if _legacy_migrated(legacy):
        raise LegacyRegistryError(
            f"{name} : {legacy.name} est marqué migré mais PostgreSQL n'a aucune preuve de migration "
            "(base restaurée d'avant la migration ?)"
        )
    raise MigrationIncompleteError(
        f"{name} : {legacy.name} n'est pas encore migré (ou la migration a été interrompue) : "
        "terminer « traderia db import-chain » avant de démarrer"
    )


def open_source_of_truth(engine: Engine, name: str, *, legacy: Path | None = None) -> PgChainedStream:
    """Ouvre le registre ``name`` dans PostgreSQL après les vérifications du module ; ``legacy`` est le chemin du
    journal fichier du 1.1 de cette catégorie, s'il en a existé un."""
    cat = category(name)
    stream = PgChainedStream(engine, cat.table, cat.stream)
    try:
        with engine.connect() as connection:
            proof = read_migration_proof(connection, cat.table, cat.stream)
        records = stream.read()
    except DBAPIError as exc:
        raise SourceOfTruthUnavailableError(
            f"{name} : PostgreSQL indisponible ; aucun repli vers un registre fichier"
        ) from exc
    except ChainIntegrityError as exc:
        raise SourceOfTruthIntegrityError(f"{name} : chaîne PostgreSQL invalide ({exc})") from exc
    if legacy is not None:
        _check_legacy(legacy, proof, name)
    if proof is not None and proof.head is not None:
        try:
            check_checkpoint(records, proof.head, stream.name)
        except ChainIntegrityError as exc:
            raise SourceOfTruthIntegrityError(
                f"{name} : PostgreSQL ne contient plus les enregistrements migrés (restauration antérieure ?)"
            ) from exc
    return stream
