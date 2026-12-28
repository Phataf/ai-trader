"""La preuve que les alertes marchent, lue hors de la boucle d'un compte XM (ADR 0058, question 7).

Le chien de garde écrit un petit fichier ; sans lui, aucune entrée. **Une lecture peut ne jamais rendre la main** : un
antivirus, un disque en panne. Dans le fil de la boucle, elle retiendrait toutes les fermetures. Un fil à part lit donc
le fichier sans cesse, une lecture à la fois. La boucle prend la dernière lecture finie, sans attendre.

- **Ce que vaut cette lecture, et quand le dire** : ``control_service.xm_alerts_watch``.
- **Un fil mort n'est pas relancé** : le service redémarre. Bloqué, il ne laisse qu'une seule lecture en suspens.
- **L'arrêt du service n'attend jamais ce fil** : ``stop`` ne fait que demander, et le fil ne retient pas le programme.
- **Le chemin se juge deux fois** : tel que donné, avant tout accès, puis liens suivis. Fichier absent : le service
  démarre, entrées fermées.

``doubts`` ne s'appelle que du fil de la boucle, et jamais pour une sortie. **Le service l'appelle aussi une fois par
passage**, sans regarder sa réponse : la boucle ne demande les doutes que si rien d'autre ne ferme déjà les entrées, et
les lignes au journal se tairaient alors. ``control`` et ``notify`` ne se connaissent pas : les champs se recopient ici.
"""

from __future__ import annotations

import ctypes
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Final

from traderia.control.alerts_gate import AlertsAbsent, AlertsFacts
from traderia.control_service.xm_alerts_watch import (
    READING_PERIOD_SECONDS,
    WINDOWS_FIXED_DRIVE,
    AlertsWatch,
    ReaderThread,
    Reading,
    require_fixed_drive,
)
from traderia.core.contracts.enums import DataOrigin
from traderia.core.ports import Clock
from traderia.notify.alerts_file import AlertsFile, AlertsUnread, read_alerts_file

THREAD_NAME: Final = "xm-alerts"


def drive_kind(root: str) -> int:
    """Le genre du lecteur, d'après Windows. Ailleurs, aucun service XM ne tourne : seuls les essais passent."""
    if sys.platform != "win32":
        return WINDOWS_FIXED_DRIVE
    library = ctypes.WinDLL("kernel32", use_last_error=True)
    library.GetDriveTypeW.argtypes = [ctypes.c_wchar_p]
    library.GetDriveTypeW.restype = ctypes.c_uint
    return int(library.GetDriveTypeW(root))


def local_file(path: Path, kind: Callable[[str], int] = drive_kind) -> Path:
    """Le chemin réel, liens suivis une fois pour toutes. Suivre un lien touche au disque : le chemin se juge avant."""
    require_fixed_drive(path, kind)
    real = path.resolve()
    require_fixed_drive(real, kind)
    return real


class XmAlerts:
    def __init__(
        self,
        path: Path,
        *,
        account_ref: str,
        data_origin: DataOrigin,
        clock: Clock,
        monotonic: Callable[[], float],
        read: Callable[[Path], AlertsFile | AlertsUnread] = read_alerts_file,
    ) -> None:
        """``monotonic`` est lue par les deux fils. ``account_ref`` et ``data_origin`` sont ceux du service."""
        self._path = local_file(path)
        self._clock = clock
        self._monotonic = monotonic
        self._read = read
        self._watch = AlertsWatch(account_ref=account_ref, data_origin=data_origin, monotonic=monotonic)
        self._last: Reading | None = None  # remplacée en une fois par le fil de lecture, jamais modifiée
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._follow, name=THREAD_NAME, daemon=True)
        self._died: str | None = None  # type de l'erreur qui a fini le fil

    def start(self) -> None:
        """Une seule fois : un fil ne se relance pas (``RuntimeError``)."""
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def doubts(self) -> tuple[str, ...]:
        """Ce qui ferme les entrées, vide si rien. N'attend jamais ; ne lit jamais le disque."""
        monotonic, now = self._monotonic(), self._clock.now()  # ensemble : leur écart dit si l'heure a reculé
        return self._watch.judged(self._last, now=now, monotonic=monotonic, reader=self._reader())

    def _reader(self) -> ReaderThread:
        alive = self._thread.is_alive()  # avant le type : un fil fini l'a déjà noté
        return ReaderThread(
            started=self._thread.ident is not None,
            alive=alive,
            stopping=self._stop.is_set(),
            error_type=self._died,
        )

    def _follow(self) -> None:
        """Le fil de lecture. Une erreur imprévue le finit : la dernière lecture vieillit et ferme les entrées."""
        try:
            while not self._stop.is_set():
                begun = self._monotonic()
                self._last = Reading(begun, _copied(self._read(self._path)))
                self._stop.wait(READING_PERIOD_SECONDS)
        except Exception as error:  # la boucle le dira, type seul : Python écrirait le texte, donc le chemin
            self._died = type(error).__name__


def _copied(found: AlertsFile | AlertsUnread) -> AlertsFacts | AlertsAbsent:
    if isinstance(found, AlertsUnread):
        return AlertsAbsent(found.value)
    return AlertsFacts(
        account_ref=found.account_ref,
        data_origin=found.data_origin,
        checked_at=found.checked_at,
        remote_accepted_at=found.remote_accepted_at,
        remote_failing_since=found.remote_failing_since,
    )


__all__ = ["THREAD_NAME", "XmAlerts", "drive_kind", "local_file"]
