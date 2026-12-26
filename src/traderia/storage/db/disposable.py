"""Garde du service XM en développement : la seule base admise est celle d'un essai (ADR 0058, § 3, barrière 3).

Une base d'essai est jetable, de type ``SIMULATION``, et son nom commence par ``traderia_test_``. Le nom se lit **dans
la base elle-même**, jamais dans un réglage. Tout autre nom refuse : la base du propriétaire, DEV-SIM et leurs copies.

Le service a deux connexions, une par rôle. Les deux sont lues et doivent ouvrir la même base. Ce module ne lit rien
d'autre et ne décide pas du démarrage : il rend les raisons de refuser, qui nomment ce qui diffère, jamais la valeur.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from sqlalchemy import Engine, text

from traderia.core.provenance import EnvironmentKind

from .environment import read_environment_kind

_DISPOSABLE: Final = re.compile(r"traderia_test_[a-z0-9_]+")


@dataclass(frozen=True, slots=True)
class DisposableFacts:
    """Ce que la base dit d'elle-même sous le rôle connecté."""

    database: str
    role: str
    kind: EnvironmentKind | None


def read_disposable_facts(engine: Engine) -> DisposableFacts:
    with engine.connect() as connection:
        row = connection.execute(text("SELECT current_database() AS db, current_user AS role")).one()
        kind = read_environment_kind(connection)
    return DisposableFacts(database=str(row.db), role=str(row.role), kind=kind)


def disposable_refusals(facts: Mapping[str, DisposableFacts]) -> tuple[str, ...]:
    """Toutes les raisons de refuser, vide si la base est celle d'un essai. ``facts`` : un fait par rôle attendu."""
    if not facts:
        return ("aucune base lue",)
    refusals = [
        f"connexion {role} : {reason}"
        for role, read in facts.items()
        for passed, reason in (
            (_DISPOSABLE.fullmatch(read.database) is not None, "nom qui n'est pas celui d'une base d'essai"),
            (read.kind is EnvironmentKind.SIMULATION, "base sans type SIMULATION"),
            (read.role == role, "rôle différent du rôle attendu"),
        )
        if not passed
    ]
    if len({read.database for read in facts.values()}) > 1:
        refusals.append("les deux connexions n'ouvrent pas la même base")
    return tuple(refusals)


__all__ = ["DisposableFacts", "disposable_refusals", "read_disposable_facts"]
