"""Ce que l'écran dit quand le service XM refuse de démarrer (ADR 0058, § 7).

Une position ouverte n'est alors suivie par personne, et seul son stop la protège. L'écran dit donc **toujours** de
regarder le terminal. Il ne dit jamais que le compte est vide : ni la base ni ce programme ne l'ont vérifié. Une base
muette, une base en retard et une base qui ne connaît rien se disent de la même façon.

Les lignes se lisent de haut en bas. Après la cause vient d'abord, s'il y en a peut-être un, l'autre programme à
chercher : fermer à la main ce qu'il ferme déjà n'est pas anodin. Puis la position que la base connaît peut-être.
``entry_may_be_open`` juge ce que vaut une entrée signée : le doute la garde ouverte.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Final

from traderia.core.contracts.enums import CommandStatus

from .xm_start import StartStep

LOOK: Final = (
    "Regardez le terminal : une position ou un ordre peut y être ouvert. Ce programme ne surveille rien, et il n'a pas "
    "vérifié que le compte est vide."
)
KNOWN_OPEN: Final = (
    "D'après la base, une position est peut-être encore ouverte sur ce compte. Regardez-la : vérifiez son stop, et "
    "fermez-la à la main si elle doit l'être."
)

# Un programme arrêté brutalement garde son bail 30 secondes de plus (migration 0007).
_WAIT: Final = "Si vous venez de l'arrêter, attendez 30 secondes avant de relancer."

_SEARCH_FIRST: Final[Mapping[StartStep, str]] = {
    StartStep.TERMINAL: "Un autre programme le tient peut-être : cherchez-le avant de fermer une position à la main.",
    StartStep.LEASE: (
        "Un autre programme surveille peut-être ce compte : cherchez-le avant de fermer une position à la main."
    ),
}

_SAID: Final[Mapping[StartStep, tuple[str, ...]]] = {
    StartStep.SCOPE: (
        "ce compte, cette base ou ce courtier n'est pas celui permis.",
        "N'insistez pas : relisez la configuration.",
    ),
    StartStep.READ_LOCK: (
        "une autre lecture de MetaTrader 5 est en cours sur ce poste, ou le service y tourne déjà, peut-être figé. "
        "Cherchez-le avant de fermer une position à la main.",
        "Une lecture finit seule : attendez, puis relancez. Un service figé garde tout : fermez-le.",
        _WAIT,
    ),
    StartStep.DECLARATION: (
        "l'heure du serveur ou le numéro du programme est mal déclaré.",
        "Corrigez la déclaration du compte.",
    ),
    StartStep.DATABASE: (
        "la base ne répond pas, ou n'a pas la version et les limites de durée attendues.",
        "Vérifiez PostgreSQL.",
    ),
    StartStep.TERMINAL: (
        "le terminal est fermé, lancé deux fois, ou tenu par un autre programme.",
        "Ouvrez le bon terminal, un seul.",
        _WAIT,
    ),
    StartStep.LEASE: (
        "la base ne reconnaît pas ce compte, ou un autre programme le sert déjà.",
        _WAIT,
    ),
    StartStep.CONNECTION: (
        "le terminal ne montre pas le compte attendu, ou ne répond pas.",
        "Vérifiez le compte affiché dans le terminal.",
    ),
    StartStep.ASSEMBLY: (
        "une pièce du programme manque, ou parle d'un autre compte ou d'un autre numéro.",
        "Aucun réglage à changer : c'est un défaut du programme. Gardez le journal.",
    ),
}

_NOTHING_OPENED: Final = frozenset(
    {
        CommandStatus.PENDING,  # signée, jamais partie
        CommandStatus.REJECTED,
        CommandStatus.CANCELLED,
        CommandStatus.EXPIRED,
        CommandStatus.FAILED,
    }
)
_EXECUTED: Final = frozenset({CommandStatus.FILLED, CommandStatus.PARTIALLY_FILLED})


def refusal_words(step: StartStep, *, known_open: bool) -> tuple[str, ...]:
    """Une ligne par élément. ``known_open`` faux veut dire « la base n'en montre pas, ou n'a pas répondu »."""
    cause, *gestures = _SAID[step]
    search = (_SEARCH_FIRST[step],) if step in _SEARCH_FIRST else ()
    known = (KNOWN_OPEN,) if known_open else ()
    return (f"Le service n'a pas démarré (étape {step.value}) : {cause}", *search, *known, LOOK, *gestures)


def entry_may_be_open(status: CommandStatus, *, noted_at: datetime | None, photographed_at: datetime | None) -> bool:
    """Une entrée signée a-t-elle peut-être laissé une position ouverte ? À demander quand la dernière photographie du
    compte n'en montre aucune : prise après l'exécution, elle dit que la position est finie."""
    if status in _NOTHING_OPENED:
        return False
    if status not in _EXECUTED:
        return True
    return noted_at is None or photographed_at is None or photographed_at <= noted_at


__all__ = ["KNOWN_OPEN", "LOOK", "entry_may_be_open", "refusal_words"]
