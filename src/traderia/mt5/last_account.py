"""Dernier compte du terminal désigné, lu dans son fichier de réglages avant tout appel à MetaTrader 5.

``initialize`` se rattache au compte que le terminal tient déjà : sans ce contrôle, un autre compte n'est vu qu'après le
rattachement et une lecture. Ce module lit un seul fichier, ``Config\\common.ini``, dans le dossier du terminal de
l'entrée du compte, et répond par vrai, faux ou ``None`` (illisible). Il ne cherche ni ne liste aucun dossier, n'écrit
jamais, et rien de ce qu'il lit ne sort d'ici : ni numéro, ni serveur, ni erreur d'origine.

Deux hypothèses, à constater par le propriétaire sur le compte A (``docs/runbook/xm-facts.md``) :

- H-LAST-ACCOUNT-KEY : la section ``[Common]`` porte ``Login`` et ``Server`` du dernier compte, une fois chacun. Si elle
  est fausse, toute lecture est refusée (``LAST_ACCOUNT_UNREADABLE``) ;
- H-LAST-ACCOUNT-WRITE : le terminal les écrit dès la connexion. S'il ne les écrit qu'à sa fermeture, ce contrôle ne
  voit que le compte de la séance précédente : un changement de compte lui échappe, et un compte juste ouvert pour la
  première fois est refusé tant que le terminal n'a pas été fermé puis rouvert.

Un compte présent dans la liste du terminal sans être connecté n'est pas vu. Un terminal lancé sans ``/portable`` écrit
ses réglages ailleurs : le fichier lu ici est alors ancien, et c'est le palier terminal qui refuse, après le
rattachement.

Ce contrôle s'ajoute au regard du propriétaire et aux contrôles ``ACCOUNT_*`` qui suivent le rattachement ; il ne les
remplace pas.
"""

from __future__ import annotations

import codecs
from pathlib import Path
from typing import Final

SETTINGS: Final = ("Config", "common.ini")
"""Le seul fichier lu, sous le dossier du terminal désigné."""
SECTION: Final = "common"
LOGIN: Final = "login"
SERVER: Final = "server"
MAX_BYTES: Final = 1_048_576
"""Au-delà, le fichier n'est pas celui attendu : illisible, sans être gardé en entier."""


def holds_account(terminal_path: str, login: int, server: str) -> bool | None:
    """Vrai si le dernier compte du terminal est ``login`` sur ``server``, faux si c'en est un autre. ``None`` si le
    fichier ne permet pas de le dire : absent, trop long, autre encodage, section ou ligne absente, vide ou en double.
    Jamais d'exception pour un contenu inattendu : elle pourrait le citer."""
    raw = _read(Path(terminal_path))
    found = None if raw is None else _last_account(raw)
    return None if found is None else found == (login, server)


def _read(terminal: Path) -> bytes | None:
    if not terminal.is_absolute():
        return None
    try:
        with terminal.parent.joinpath(*SETTINGS).open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
    except (OSError, ValueError):
        return None
    return raw if len(raw) <= MAX_BYTES else None


def _last_account(raw: bytes) -> tuple[int, str] | None:
    """Numéro et serveur de la section ``[Common]`` d'un texte UTF-16 LE avec BOM. Une dernière ligne sans fin de ligne
    est ignorée : le terminal réécrit peut-être ce fichier, et un nom de serveur coupé pourrait en être un autre."""
    if not raw.startswith(codecs.BOM_UTF16_LE):
        return None
    try:
        text = raw.removeprefix(codecs.BOM_UTF16_LE).decode("utf-16-le")
    except UnicodeDecodeError:
        return None
    sections: list[str] = []
    values: dict[str, list[str]] = {LOGIN: [], SERVER: []}
    for line in text.replace("\r\n", "\n").split("\n")[:-1]:
        if line.startswith("[") and line.endswith("]"):
            sections.append(line[1:-1].lower())
            continue
        key, separator, value = line.partition("=")
        if separator and sections and sections[-1] == SECTION and key.lower() in values:
            values[key.lower()].append(value)
    logins, servers = values[LOGIN], values[SERVER]
    if sections.count(SECTION) != 1 or len(logins) != 1 or len(servers) != 1:
        return None
    number, server = logins[0], servers[0]
    if not (number.isascii() and number.isdigit()) or len(number) > 20 or not server.strip():
        return None
    return int(number), server
