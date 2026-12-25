"""Liste approuvée par le propriétaire : lecture stricte, une ligne inconnue la rend tout entière inutilisable."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Final

from scripts.merge_queue.policy import ADOPTABLE

HEADER: Final = "LISTE-FUSIONS v1"
MAX_VALIDITY: Final = timedelta(days=7)
_INSTANT: Final = r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}Z)"
_WINDOW: Final = re.compile(rf"(valable|gel)\s+{_INSTANT}\s+(?:a|à)\s+{_INSTANT}")
_SALT: Final = re.compile(r"alea\s+[0-9a-f]{32}")
_ENTRY: Final = re.compile(r"(\d{1,6})((?:\s+[a-z]+=\S+)+)")
_SHA: Final = re.compile(r"[0-9a-f]{40}")
_KEYS: Final = frozenset({"tete", "inclut", "apres", "sensible", "brouillon", "adopte"})
LEAVE_DRAFT: Final = "sortir"


class ApprovalError(ValueError):
    """Liste refusée. Le message ne recopie jamais une ligne : elle peut porter l'horaire d'une séance."""


@dataclass(frozen=True, slots=True)
class Window:
    start: datetime
    end: datetime


@dataclass(frozen=True, slots=True)
class Entry:
    """Une PR approuvée à un commit précis."""

    number: int
    head: str
    includes: frozenset[int] = field(default_factory=frozenset)
    after: frozenset[int] = field(default_factory=frozenset)
    labels: frozenset[str] = field(default_factory=frozenset)
    leave_draft: bool = False
    adopts: frozenset[str] = field(default_factory=frozenset)


@dataclass(frozen=True, slots=True)
class Approval:
    validity: Window
    freezes: tuple[Window, ...]
    entries: tuple[Entry, ...]
    digest: str

    def is_open(self, now: datetime, lead: timedelta = timedelta(0)) -> bool:
        """Vrai si la liste est valable de ``now`` à ``now + lead`` et qu'aucun gel ne touche cet intervalle."""
        until = now + lead
        frozen = any(freeze.start <= until and now < freeze.end for freeze in self.freezes)
        return self.validity.start <= now and until < self.validity.end and not frozen


def _meaningful_lines(text: str) -> list[str]:
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return [line for line in lines if line and not line.startswith("#")]


def digest(text: str) -> str:
    """Empreinte des lignes utiles : les espaces, les fins de ligne et les commentaires ne la changent pas.

    Elle est publique. La ligne ``alea`` empêche d'y retrouver les horaires en essayant toutes les heures possibles.
    """
    return hashlib.sha256("\n".join(_meaningful_lines(text)).encode()).hexdigest()


def _window(match: re.Match[str], position: int) -> Window:
    try:
        start, end = (datetime.strptime(match[i], "%Y-%m-%dT%H:%MZ").replace(tzinfo=UTC) for i in (2, 3))
    except ValueError as error:
        raise ApprovalError(f"ligne {position} : date impossible") from error
    if end <= start:
        raise ApprovalError(f"ligne {position} : la fin précède le début")
    return Window(start, end)


def _numbers(value: str, position: int) -> frozenset[int]:
    parts = value.split(",")
    if not all(part.isdecimal() for part in parts) or len(set(parts)) != len(parts):
        raise ApprovalError(f"ligne {position} : numéros de PR attendus, séparés par des virgules")
    return frozenset(int(part) for part in parts)


def _entry(match: re.Match[str], position: int) -> Entry:
    pairs = [pair.split("=", 1) for pair in match[2].split()]
    fields = dict(pairs)
    if len(fields) != len(pairs) or not fields.keys() <= _KEYS:
        raise ApprovalError(f"ligne {position} : champ inconnu ou répété")
    if not _SHA.fullmatch(fields.get("tete", "")):
        raise ApprovalError(f"ligne {position} : « tete » demande une empreinte complète de 40 caractères")
    if fields.get("brouillon", LEAVE_DRAFT) != LEAVE_DRAFT:
        raise ApprovalError(f"ligne {position} : « brouillon » n'accepte que « {LEAVE_DRAFT} »")
    adopts = frozenset(fields["adopte"].split(",")) if "adopte" in fields else frozenset()
    if not adopts <= ADOPTABLE:
        raise ApprovalError(f"ligne {position} : « adopte » n'accepte que {', '.join(sorted(ADOPTABLE))}")
    return Entry(
        number=int(match[1]),
        head=fields["tete"],
        includes=_numbers(fields["inclut"], position) if "inclut" in fields else frozenset(),
        after=_numbers(fields["apres"], position) if "apres" in fields else frozenset(),
        labels=frozenset(fields["sensible"].split(",")) if "sensible" in fields else frozenset(),
        leave_draft="brouillon" in fields,
        adopts=adopts,
    )


def _check_numbers(entries: list[Entry]) -> None:
    listed = [entry.number for entry in entries] + [number for entry in entries for number in entry.includes]
    if len(set(listed)) != len(listed):
        raise ApprovalError("une PR figure deux fois dans la liste")
    seen: set[int] = set()
    for entry in entries:
        if not entry.after <= seen:
            raise ApprovalError(f"PR {entry.number} : « apres » cite une PR absente des lignes précédentes")
        seen |= {entry.number} | entry.includes


def parse_approval(text: str) -> Approval:
    """Lit la liste entière ou la refuse entière."""
    salts = 0
    lines = _meaningful_lines(text)
    if not lines or lines[0] != HEADER:
        raise ApprovalError(f"la première ligne doit être « {HEADER} »")
    validity: list[Window] = []
    freezes: list[Window] = []
    entries: list[Entry] = []
    for position, line in enumerate(lines[1:], start=2):
        if window := _WINDOW.fullmatch(line):
            (validity if window[1] == "valable" else freezes).append(_window(window, position))
        elif entry := _ENTRY.fullmatch(line):
            entries.append(_entry(entry, position))
        elif _SALT.fullmatch(line):
            salts += 1
        else:
            raise ApprovalError(f"ligne {position} illisible")
    if len(validity) != 1:
        raise ApprovalError("une seule ligne « valable » est attendue")
    if validity[0].end - validity[0].start > MAX_VALIDITY:
        raise ApprovalError(f"la liste vaut plus de {MAX_VALIDITY.days} jours")
    if salts != 1:
        raise ApprovalError("une seule ligne « alea » est attendue, suivie de 32 chiffres hexadécimaux au hasard")
    if any(gel.end <= validity[0].start or gel.start >= validity[0].end for gel in freezes):
        # Sans doute une faute de date : ce gel ne protégerait rien.
        raise ApprovalError("un gel est entièrement hors de la période de validité")
    if not entries:
        raise ApprovalError("aucune PR dans la liste")
    _check_numbers(entries)
    return Approval(validity[0], tuple(freezes), tuple(entries), digest(text))
