"""Le fichier qui dit si les alertes marchent (ADR 0058, question 7). Le chien de garde l'écrit, le service XM le relit.

Hors de la base : une base en panne ne doit pas cacher des alertes en panne. Écrit en une fois : le lecteur voit
l'ancien ou le nouveau, jamais un mélange. Un seul programme l'écrit.

- ``checked_at`` : dernier relevé **complet**. Si le chien de garde n'a pas pu lire le journal du service, il n'écrit
  pas de nouvelle heure.
- ``remote_accepted_at`` : dernier message accepté par Telegram ; ``None`` si aucun.
- ``remote_failing_since`` : premier message refusé par Telegram depuis celui-là ; ``None`` si aucun. Le courriel de
  secours ne compte pas.

Aucun secret, salon, adresse, numéro de compte, serveur, prix ni texte d'erreur. Le fichier ne dit que des faits : ce
qu'ils permettent se juge dans ``traderia.control.alerts_gate``. Il n'est pas signé : le poste est supposé sûr.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, Final

from traderia.core.contracts.enums import DataOrigin

VERSION: Final = 1
MAX_BYTES: Final = 4096
_ACCOUNT_REF: Final = re.compile(r"[a-z0-9][a-z0-9-]{2,39}")  # ``AccountRef`` du noyau
_FIELDS: Final = frozenset(
    {"version", "account_ref", "data_origin", "checked_at", "remote_accepted_at", "remote_failing_since"}
)
# Un antivirus ou le lecteur peut tenir le fichier un instant
_WRITE_ATTEMPTS: Final = 20
_WRITE_PAUSE: Final = 0.05
_READ_ATTEMPTS: Final = 5
_READ_PAUSE: Final = 0.002  # dix millisecondes au plus : une entrée attend, rien d'autre


@dataclass(frozen=True, slots=True, kw_only=True)
class AlertsFile:
    account_ref: str  # référence interne, jamais le numéro du compte
    data_origin: DataOrigin
    checked_at: datetime
    remote_accepted_at: datetime | None
    remote_failing_since: datetime | None

    def __post_init__(self) -> None:
        if _ACCOUNT_REF.fullmatch(self.account_ref) is None:
            raise ValueError("référence de compte invalide")
        for stamp in (self.checked_at, self.remote_accepted_at, self.remote_failing_since):
            if stamp is not None and stamp.utcoffset() != timedelta(0):
                raise ValueError("heure en UTC à fuseau explicite attendue")


class AlertsUnread(StrEnum):
    MISSING = "MISSING"
    UNREADABLE = "UNREADABLE"


def write_alerts_file(path: Path, alerts: AlertsFile) -> None:
    """Remplace le fichier en une fois. ``OSError`` si c'est impossible : l'ancien reste, vieillit et ferme les
    entrées."""
    data = _encoded(alerts)
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temporary = Path(name)
    try:
        with os.fdopen(handle, "wb") as opened:
            opened.write(data)
            opened.flush()
            os.fsync(opened.fileno())
        _patiently(lambda: temporary.replace(path), _WRITE_ATTEMPTS, _WRITE_PAUSE)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def read_alerts_file(path: Path) -> AlertsFile | AlertsUnread:
    """Ne lève pas, quel que soit le contenu : ce qui n'est pas exactement attendu est illisible."""
    try:
        data = _patiently(lambda: _head(path), _READ_ATTEMPTS, _READ_PAUSE)
    except FileNotFoundError:
        return AlertsUnread.MISSING
    except OSError:
        return AlertsUnread.UNREADABLE
    try:
        return _decoded(data)
    except (ValueError, RecursionError):  # ``JSONDecodeError`` et ``UnicodeDecodeError`` sont des ``ValueError``
        return AlertsUnread.UNREADABLE


def _patiently[T](act: Callable[[], T], attempts: int, pause: float) -> T:
    for _ in range(attempts - 1):
        try:
            return act()
        except PermissionError:  # Windows : l'autre programme tient le fichier
            time.sleep(pause)
    return act()


def _head(path: Path) -> bytes:
    with path.open("rb") as opened:
        return opened.read(MAX_BYTES + 1)


def _encoded(alerts: AlertsFile) -> bytes:
    """Sans fin de ligne : un fichier coupé, même du dernier octet, n'est jamais lisible."""
    fields = {
        "version": VERSION,
        "account_ref": alerts.account_ref,
        "data_origin": alerts.data_origin.value,
        "checked_at": _text(alerts.checked_at),
        "remote_accepted_at": None if alerts.remote_accepted_at is None else _text(alerts.remote_accepted_at),
        "remote_failing_since": None if alerts.remote_failing_since is None else _text(alerts.remote_failing_since),
    }
    return json.dumps(fields).encode("ascii")


def _decoded(data: bytes) -> AlertsFile:
    if len(data) > MAX_BYTES:
        raise ValueError("fichier trop gros")
    fields = json.loads(data.decode("ascii"), object_pairs_hook=_once)
    if not isinstance(fields, dict) or fields.keys() != _FIELDS:
        raise ValueError("champs inattendus")
    if type(fields["version"]) is not int or fields["version"] != VERSION:  # ``True`` et ``1.0`` valent 1
        raise ValueError("version inconnue")
    checked_at = _stamp(fields["checked_at"])
    if checked_at is None:
        raise ValueError("heure du relevé absente")
    return AlertsFile(
        account_ref=_string(fields["account_ref"]),
        data_origin=DataOrigin(_string(fields["data_origin"])),
        checked_at=checked_at,
        remote_accepted_at=_stamp(fields["remote_accepted_at"]),
        remote_failing_since=_stamp(fields["remote_failing_since"]),
    )


def _once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("champ en double")
    return found


def _string(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("texte attendu")
    return value


def _text(stamp: datetime) -> str:
    return stamp.isoformat(timespec="microseconds")


def _stamp(value: object) -> datetime | None:
    """L'écriture exacte de ``_text``, et elle seule."""
    if value is None:
        return None
    text = _string(value)
    stamp = datetime.fromisoformat(text)
    if _text(stamp) != text:
        raise ValueError("heure mal écrite")
    return stamp


__all__ = ["MAX_BYTES", "VERSION", "AlertsFile", "AlertsUnread", "read_alerts_file", "write_alerts_file"]
