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

Une erreur d'écriture du fichier remonte à celui qui écrit, comme avant ce module. Une erreur de l'écran ne remonte
jamais. Limite : le fichier lui-même est supposé rapide, donc sur un disque du poste.
"""

from __future__ import annotations

import io
import json
import os
import sys
import threading
import traceback
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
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


_ACTIVE: Final[list[UnblockedConsole]] = []
"""Au plus une sortie par programme ; la dernière posée est la bonne."""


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
        self._lock = threading.Lock()
        self.output = _Output(original)

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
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


class UnblockedConsole:
    """Rendu par ``unblocked_console``. ``scrubber`` : à donner à ``configure_logging``, pour un seul filtre."""

    def __init__(self) -> None:
        self.scrubber = SecretScrubber()
        self._screen = _Screen()
        self._file: TextIO | None = None
        self._closed = False
        self._lock = threading.Lock()

    @property
    def dropped(self) -> int:
        """Lignes que l'écran n'a pas montrées et ne montrera pas."""
        return self._screen.dropped

    def drained(self, seconds: float) -> bool:
        return self._screen.drained(seconds)

    def keep_in(self, path: Path, *, title: str, at: datetime) -> None:
        """Ouvre le journal à la suite, jamais par-dessus, et y écrit une première ligne qui sépare deux passages."""
        path.parent.mkdir(parents=True, exist_ok=True)
        torn = _ends_without_a_newline(path)
        self._file = path.open("a", encoding="utf-8", errors="replace", newline="\n")
        if torn:
            self._keep("\n")
        when = at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        sys.stdout.write(f"===== Démarrage : {title} ; {when} ; processus {os.getpid()} =====\n")

    def take(self, output: _Output, text: str) -> None:
        clean = scrub_text(text, self.scrubber)
        with self._lock:
            if self._closed:
                output.late(clean)
                return
            try:
                self._keep(clean)
            finally:
                self._screen.add(output, clean)

    def close(self, *streams: _Lines) -> None:
        for stream in streams:
            stream.finish()
        ended = self._screen.close(SCREEN_WAIT_SECONDS)
        with self._lock:
            self._closed = True
            if ended:
                for stream in streams:
                    stream.output.close()
            if self._file is None:
                return
            try:
                if self._screen.unseen:
                    line = {"count": self._screen.unseen, "event": "screen.lines_dropped", "level": "warning"}
                    self._keep(json.dumps(line, sort_keys=True) + "\n")
            finally:
                self._file.close()

    def _keep(self, text: str) -> None:
        if self._file is not None:
            self._file.write(text)
            self._file.flush()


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
    "SCREEN_LINES",
    "SCREEN_WAIT_SECONDS",
    "SESSION_JOURNALS",
    "UnblockedConsole",
    "active_console",
    "unblocked_console",
]
