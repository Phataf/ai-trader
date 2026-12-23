"""Sortie d'un service que son écran ne peut jamais retenir.

Sous Windows, un texte sélectionné dans la fenêtre d'un programme bloque sa prochaine écriture jusqu'à la fin de la
sélection. Le 23/12, le service simulé a attendu 59 secondes ainsi, et une commande approuvée est devenue trop vieille.

``unblocked_console`` remplace ``sys.stdout`` et ``sys.stderr`` pendant la vie du programme. Journaux JSON, messages
simples et erreurs de la ligne de commande suivent donc tous le même chemin :

1. filtre des secrets (``scrub_text``), ligne entière ;
2. fichier du journal, écrit et vidé avant de rendre la main ;
3. écran, par un fil à part et une file bornée. File pleine : la ligne manque à l'écran seulement, elle est comptée, et
   l'écran dit combien il en manque dès qu'il avance de nouveau.

Avant ``keep_in``, aucun fichier n'est ouvert : une commande mal écrite ne dit son erreur qu'à l'écran. À la sortie, le
programme laisse ``SCREEN_WAIT_SECONDS`` à l'écran pour finir, puis part sans lui.

Une erreur qui remonte jusqu'ici est dite en une ligne, avec son type et l'endroit, puis remonte sans la trace que
Python écrirait lui-même : cette trace attendrait l'écran, et son texte peut citer la base.

Ni l'écran ni le fichier ne lèvent jamais d'erreur chez celui qui écrit. Seule l'ouverture, dans ``keep_in``, refuse le
démarrage. Ensuite, un fichier non écrit, ou moins de ``MIN_FREE_BYTES`` libres, se lit dans ``entries_held`` : le
service ne prend plus aucune entrée et ses sorties continuent ; le producteur s'arrête. L'écran le dit une fois, chaque
ligne suivante réessaie, et la première ligne écrite dit combien il en manque.

Python peut ramasser un objet au milieu d'une écriture, et cet objet peut écrire lui aussi. Un seul verrou, réentrant,
couvre donc tout le chemin, et le fil de l'écran ne le prend jamais : ce qu'il écrit ainsi attend la ligne
suivante, ou la fin du programme.

Limite : le fichier lui-même est supposé rapide, donc sur un disque du poste.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import sys
import threading
import traceback
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Final, TextIO

from .logging import SecretScrubber, scrub_text

SESSION_JOURNALS: Final = Path("state/simulation/journaux")
"""Un fichier par session simulée et par programme, à la suite, hors du dépôt (``state/`` est ignoré par git)."""

SCREEN_LINES: Final = 2000
"""Écritures gardées pour un écran en retard. Valeur choisie : plus que toute la répétition du 23/12."""

SCREEN_WAIT_SECONDS: float = 3.0
"""Temps laissé à l'écran pour finir à la sortie. Valeur choisie."""

_UNWRITTEN: Final = "fichier non écrit : aucune nouvelle entrée, les sorties continuent"

MIN_FREE_BYTES: Final = 1_000_000_000
"""Place libre sous laquelle aucune entrée ne se prend. Valeur choisie : des journées entières de journal."""


_ACTIVE: Final[list[UnblockedConsole]] = []
"""Au plus une sortie par programme ; la dernière posée est la bonne."""


class JournalUnavailableError(OSError):
    """Le journal de la session ne peut pas s'ouvrir : le programme ne démarre pas."""


class _Output:
    """Écriture directe dans un flux, sans son tampon : un fil bloqué dans l'écriture ne garde alors aucun verrou que la
    fin de Python attendrait. Un flux sans descripteur, comme celui d'un essai, s'écrit normalement."""

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream
        self._raw: io.RawIOBase | None = None
        self._encoding = "utf-8"
        try:
            stream.flush()
            self._raw = os.fdopen(os.dup(stream.fileno()), "wb", buffering=0)
            self._encoding = stream.encoding or self._encoding
        except (AttributeError, OSError, ValueError):
            self._raw = None

    def show(self, text: str) -> None:
        if self._raw is None:
            self._stream.write(text)
            self._stream.flush()
            return
        left = memoryview(text.replace("\n", os.linesep).encode(self._encoding, "replace"))
        while left:
            written = self._raw.write(left)
            if not written:
                raise OSError("écran muet")
            left = left[written:]

    def late(self, text: str) -> None:
        """Une ligne écrite après la fin du programme utile."""
        self._stream.write(text)
        self._stream.flush()

    def close(self) -> None:
        """Seulement quand le fil est fini : fermer un descripteur où il écrit encore pourrait attendre l'écran."""
        if self._raw is not None:
            self._raw.close()


class _Screen:
    """Un fil et une file bornée. Le fil n'écrit jamais en tenant le verrou : seul l'écran attend l'écran."""

    def __init__(self) -> None:
        self._waiting: deque[tuple[_Output, str]] = deque()
        self._ready = threading.Condition()
        self._missed = 0  # lignes, depuis le dernier avis
        self._dropped = 0  # lignes, depuis le début
        self._showing = 0
        self._closing = False
        self._last: _Output | None = None
        self._thread = threading.Thread(target=self._run, name="traderia-screen", daemon=True)
        self._thread.start()

    @property
    def dropped(self) -> int:
        with self._ready:
            return self._dropped

    @property
    def unseen(self) -> int:
        """Lignes perdues pour l'écran, plus celles qui l'attendent encore."""
        with self._ready:
            return self._dropped + self._showing + sum(_count(text) for _, text in self._waiting)

    def is_current_thread(self) -> bool:
        return threading.get_ident() == self._thread.ident

    def add(self, output: _Output, text: str) -> None:
        with self._ready:
            self._last = output
            if len(self._waiting) >= SCREEN_LINES:
                self._missed += _count(text)
                self._dropped += _count(text)
                return
            self._tell_missed()
            self._waiting.append((output, text))
            self._ready.notify_all()

    def drained(self, seconds: float) -> bool:
        with self._ready:
            return self._ready.wait_for(lambda: not (self._waiting or self._missed or self._showing), seconds)

    def close(self, seconds: float) -> bool:
        """``False`` : l'écran n'a pas fini à temps. Le fil est abandonné ; il ne retient pas la fin du programme."""
        with self._ready:
            self._closing = True
            self._ready.notify_all()
        self._thread.join(seconds)
        return not self._thread.is_alive()

    def _tell_missed(self) -> None:
        if self._missed and self._last is not None:
            text = f"[écran] {self._missed} ligne(s) non affichée(s) ici, gardée(s) dans le fichier du journal.\n"
            self._waiting.append((self._last, text))
            self._missed = 0

    def _run(self) -> None:
        while True:
            with self._ready:
                self._showing = 0
                if not self._waiting:
                    self._tell_missed()
                self._ready.notify_all()
                self._ready.wait_for(lambda: bool(self._waiting) or self._closing)
                if not self._waiting:
                    return
                output, text = self._waiting.popleft()
                self._showing = _count(text)
            try:
                output.show(text)
            except (OSError, ValueError):  # fenêtre fermée : le fichier a la ligne, le service continue
                with self._ready:
                    self._dropped += _count(text)


def _count(text: str) -> int:
    return text.count("\n")


class _Lines(io.TextIOBase):
    """Remplace un flux standard. Rend des lignes entières : un secret coupé en deux écritures reste filtré."""

    encoding = "utf-8"

    def __init__(self, owner: UnblockedConsole, original: TextIO) -> None:
        self._owner = owner
        self._part = ""
        self._lock = owner.lock
        self.output = _Output(original)

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        if self._owner.postponed(self.output, text):
            return len(text)
        with self._lock:
            whole, end, self._part = (self._part + text).rpartition("\n")
            if end:
                self._owner.take(self.output, whole + end)
        return len(text)

    def finish(self) -> None:
        """Une dernière ligne sans fin de ligne."""
        with self._lock:
            part, self._part = self._part, ""
            if part:
                self._owner.take(self.output, part + "\n")


def free_bytes(folder: Path) -> int:
    return shutil.disk_usage(folder).free


def _append(raw: io.FileIO, data: bytes) -> None:
    left = memoryview(data)
    while left:
        left = left[raw.write(left) :]


class _Journal:
    """Le fichier, sans tampon : une ligne rendue est écrite. Après un échec, il se rouvre à la ligne suivante."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.missing = 0
        self._raw: io.FileIO | None = None

    def keep(self, text: str) -> None:
        try:
            if self._raw is None:
                self._open()
            if self.missing:
                self._write(_event("journal.lines_missing", "critical", self.missing))
            self._write(text)
        except OSError:
            self.missing += _count(text)  # d'abord : c'est ce compte qui retient les entrées
            self.close()
            raise
        self.missing = 0

    def close(self) -> None:
        """Ne lève jamais : sans tampon, une ligne rendue est déjà écrite, et une ligne manquée est déjà comptée."""
        raw, self._raw = self._raw, None
        if raw is not None:
            with suppress(OSError):
                raw.close()

    def _open(self) -> None:
        torn = _ends_without_a_newline(self.path)
        self._raw = io.FileIO(self.path, "a")
        if torn:
            self._write("\n")

    def _write(self, text: str) -> None:
        if self._raw is None:
            raise OSError("journal fermé")
        _append(self._raw, text.encode("utf-8", "replace"))


def _event(event: str, level: str, count: int) -> str:
    return json.dumps({"count": count, "event": event, "level": level}, sort_keys=True) + "\n"


class UnblockedConsole:
    """Rendu par ``unblocked_console``. ``scrubber`` : à donner à ``configure_logging``, pour un seul filtre."""

    def __init__(self) -> None:
        self.scrubber = SecretScrubber()
        self._screen = _Screen()
        self._file: _Journal | None = None
        self._closed = False
        self._screen_ended = False
        self._postponed: deque[tuple[_Output, str]] = deque()
        self.lock = self._lock = threading.RLock()

    @property
    def dropped(self) -> int:
        """Lignes que l'écran n'a pas montrées et ne montrera pas."""
        return self._screen.dropped

    def drained(self, seconds: float) -> bool:
        return self._screen.drained(seconds)

    def keep_in(self, path: Path, *, title: str, at: datetime) -> None:
        """Ouvre le journal à la suite, jamais par-dessus, et y écrit une première ligne qui sépare deux passages."""
        when = at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        first = f"===== Démarrage : {title} ; {when} ; processus {os.getpid()} =====\n"
        journal = _Journal(path)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            enough = free_bytes(path.parent) >= MIN_FREE_BYTES
            if enough:
                journal.keep(first)
        except OSError as error:
            raise JournalUnavailableError(f"journal impossible à écrire ({type(error).__name__})") from error
        if not enough:
            raise JournalUnavailableError("espace disque insuffisant pour le journal")
        sys.stdout.write(first)
        self._file = journal

    def entries_held(self) -> str | None:
        """Code de la retenue des entrées ; ``None`` : rien ne les retient. Se relit avant chaque entrée."""
        with self._lock:
            if self._file is None:
                return None
            if self._file.missing:
                return "JOURNAL_UNWRITTEN"
            try:
                return None if free_bytes(self._file.path.parent) >= MIN_FREE_BYTES else "DISK_SPACE_LOW"
            except OSError:
                return "DISK_SPACE_UNKNOWN"

    def take(self, output: _Output, text: str) -> None:
        """Des lignes entières. Ne lève jamais une erreur d'écriture."""
        clean = scrub_text(text, self.scrubber)
        with self._lock:
            if self._closed:
                if self._screen_ended:  # sinon l'écran est bloqué : y écrire l'attendrait
                    output.late(clean)
                return
            self._keep(output, clean)
            self._screen.add(output, clean)

    def postponed(self, output: _Output, text: str) -> bool:
        """Le fil de l'écran ne prend pas le verrou : celui qui le tient attend peut-être ce fil."""
        if self._screen.is_current_thread():
            self._postponed.append((output, text if text.endswith("\n") else text + "\n"))
            return True
        self._take_postponed()
        return False

    def _take_postponed(self) -> None:
        """Retirer sans demander d'abord : un autre fil, ou une écriture au milieu de celle-ci, a pu passer avant."""
        while True:
            try:
                waiting = self._postponed.popleft()
            except IndexError:
                return
            self.take(*waiting)

    def close(self, *streams: _Lines) -> None:
        for stream in streams:
            stream.finish()
        self._take_postponed()
        ended = self._screen.close(SCREEN_WAIT_SECONDS)
        with self._lock:
            self._take_postponed()  # ce que le fil de l'écran a écrit en finissant : pour le fichier, et compté
            self._closed, self._screen_ended = True, ended
            if ended:
                for stream in streams:
                    stream.output.close()
            if self._file is None:
                return
            try:
                if self._screen.unseen:
                    self._file.keep(_event("screen.lines_dropped", "warning", self._screen.unseen))
            except OSError:
                return  # déjà dit à l'écran, et rien d'autre à prévenir
            finally:
                self._file.close()

    def _keep(self, output: _Output, text: str) -> None:
        journal = self._file
        if journal is None:
            return
        before = journal.missing
        try:
            journal.keep(text)
        except OSError as error:
            if not before:
                kind = type(error).__name__
                self._screen.add(output, f"[journal] {_UNWRITTEN} ({kind}).\n")
            return
        if before:
            self._screen.add(output, f"[journal] écrit de nouveau ; {before} ligne(s) y manquent.\n")


def _ends_without_a_newline(path: Path) -> bool:
    """Le passage précédent est mort au milieu d'une ligne."""
    if not path.exists() or path.stat().st_size == 0:
        return False
    with path.open("rb") as stream:
        stream.seek(-1, os.SEEK_END)
        return stream.read(1) != b"\n"


def active_console() -> UnblockedConsole | None:
    """La sortie posée par ``unblocked_console`` ; ``None`` si le programme écrit directement à l'écran."""
    return _ACTIVE[-1] if _ACTIVE else None


@contextmanager
def unblocked_console(*, told: tuple[type[Exception], ...] = ()) -> Iterator[UnblockedConsole]:
    """Remplace les flux standard, puis les rend toujours. ``told`` : erreurs dont le message est sûr, donc affiché."""
    owner = UnblockedConsole()
    out, err = sys.stdout, sys.stderr
    new_out, new_err = _Lines(owner, out), _Lines(owner, err)
    sys.stdout, sys.stderr = new_out, new_err
    _ACTIVE.append(owner)
    try:
        yield owner
    except (Exception, KeyboardInterrupt) as error:
        new_err.write(f"Arrêt : {_described(error, told)}.\n")
        _silence_the_trace_of(error)
        raise
    finally:
        _ACTIVE.remove(owner)
        sys.stdout, sys.stderr = out, err
        owner.close(new_out, new_err)


def _described(error: BaseException, told: tuple[type[Exception], ...]) -> str:
    if isinstance(error, KeyboardInterrupt):
        return "Ctrl+C"
    if isinstance(error, told):
        return f"{type(error).__name__}, {error}"
    where = " < ".join(
        f"{Path(frame.filename).name}:{frame.lineno}" for frame in reversed(traceback.extract_tb(error.__traceback__))
    )
    return f"{type(error).__name__}, imprévue, à {where}"


def _silence_the_trace_of(error: BaseException) -> None:
    """Python écrirait sa trace dans le vrai flux d'erreur, donc attendrait l'écran. Le code de sortie ne change pas."""
    before = sys.excepthook

    def hook(kind: type[BaseException], found: BaseException, trace: TracebackType | None) -> None:
        if found is not error:
            before(kind, found, trace)

    sys.excepthook = hook


__all__ = [
    "MIN_FREE_BYTES",
    "SCREEN_LINES",
    "SCREEN_WAIT_SECONDS",
    "SESSION_JOURNALS",
    "JournalUnavailableError",
    "UnblockedConsole",
    "active_console",
    "free_bytes",
    "unblocked_console",
]
