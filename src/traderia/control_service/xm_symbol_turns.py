"""Quel symbole relire avant de juger une intention XM, et quand (ADR 0058, § 8).

Les caractéristiques d'un symbole et la marge d'un lot se lisent **avant** la passe qui précède le jugement. Lues
pendant, elles feraient attendre le quota plus longtemps que ne le permet un bloc bref, et aucune entrée ne serait
jugée. Cette pièce ne lit rien : elle nomme un symbole à la fois, car une fermeture attend pendant chaque lecture.

- **Juger passe avant relire.** ``due`` ne nomme qu'un symbole dont un fait manque, ou vieillirait trop avant la fin du
  jugement. S'il se relisait plus tôt, il en resterait toujours un à relire dès quatre symboles : rien ne serait jugé.
- **Une lecture commencée efface la précédente.** Ratée, elle laisse un fait manquant, et le symbole attend la moitié de
  l'âge permis. Il ne retient pas les autres. Remise à plus tard par le quota (``put_off``), elle se refait aussitôt.
- L'âge se compte depuis **avant** la lecture.
- ``room`` : trop de symboles pour les tenir tous assez jeunes. L'appelant le dit et refuse, il n'attend pas.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta


class SymbolTurns:
    """Un seul fil. ``monotonic`` : une horloge sans recul."""

    def __init__(
        self,
        *,
        limit: timedelta,
        reading: timedelta,
        judging: timedelta,
        most: int,
        monotonic: Callable[[], float],
    ) -> None:
        """``limit`` : le plus petit des âges permis à ces faits. ``reading`` : ce que dure la passe, au plus.
        ``judging`` : ce que dure ensuite le jugement, au plus. ``most`` : le nombre de symboles permis."""
        if min(reading, judging) <= timedelta(0) or reading + judging >= limit:
            raise ValueError("la passe puis le jugement doivent durer moins que l'âge permis aux faits lus avant eux")
        if most < 1:
            raise ValueError("au moins un symbole")
        self._limit = limit.total_seconds()
        self._after = (limit - judging).total_seconds()
        self._before = (limit - judging - reading).total_seconds()
        self._most = most
        self._monotonic = monotonic
        self._read: dict[str, float] = {}
        self._begun: dict[str, float] = {}  # commencée et pas finie : elle a échoué

    def room(self, wanted: frozenset[str]) -> bool:
        return len(wanted) <= self._most

    def due(self, wanted: frozenset[str], *, passed: bool = False) -> str | None:
        """Le symbole à relire maintenant : jamais lu d'abord, puis le plus ancien. ``None`` : aucun. ``passed`` : la
        passe est faite, il ne reste qu'à juger. Le quota borne ses attentes, pas la durée des appels : elle a pu durer
        plus que prévu."""
        now, usable = self._monotonic(), self._after if passed else self._before

        def waits(symbol: str) -> bool:
            if symbol in self._begun:
                return now - self._begun[symbol] >= self._limit / 2
            return symbol not in self._read or now - self._read[symbol] >= usable

        def rank(symbol: str) -> tuple[bool, float, str]:
            return symbol in self._read, self._read.get(symbol, 0.0), symbol

        return min(filter(waits, wanted), key=rank, default=None)

    def fresh(self, symbol: str) -> bool:
        return symbol in self._read and self._monotonic() - self._read[symbol] <= self._limit

    def begin(self, symbol: str) -> None:
        """À appeler avant la première lecture de ce symbole."""
        self._read.pop(symbol, None)
        self._begun[symbol] = self._monotonic()

    def done(self, symbol: str) -> None:
        """Tout ce qui se lit avant la passe a été lu pour ce symbole."""
        self._read[symbol] = self._begun.pop(symbol)

    def put_off(self, symbol: str) -> None:
        """Le quota était occupé : ce n'est pas un échec du symbole."""
        self._begun.pop(symbol)

    def forget(self) -> None:
        """La session a été renouvelée : ce qui a été lu avant ne vaut plus."""
        self._read.clear()
        self._begun.clear()


__all__ = ["SymbolTurns"]
