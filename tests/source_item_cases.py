"""Cas limites de ``SourceItem``, rejoués contre le contrat (hors ligne) et contre la table de la 0011 (intégration) :
les deux côtés acceptent et refusent la même chose. ``rule`` est la règle de la base qui refuse.

Le contrat retire les espaces autour d'un texte avant de le valider ; la table, elle, refuse une valeur brute qui en
porte là où le motif l'interdit (cas propres au test d'intégration)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class FieldCase:
    name: str
    field: str
    value: Any
    rule: str | None  # None : accepté des deux côtés


def _accepted(field: str, **values: Any) -> list[FieldCase]:
    return [FieldCase(f"{field}-{name}", field, value, None) for name, value in values.items()]


def _refused(field: str, rule: str, **values: Any) -> list[FieldCase]:
    return [FieldCase(f"{field}-{name}", field, value, rule) for name, value in values.items()]


BASE = "https://e.invalid/"
FIELD_CASES: tuple[FieldCase, ...] = (
    *_accepted("source_id", two="ab", sixty_four="a" * 64, dot_and_underscore="a_b.c-1"),
    *_refused(
        "source_id",
        "source_id",
        one="a",
        sixty_five="a" * 65,
        leading_dash="-ab",
        upper="Ab",
        space="a b",
    ),
    *_accepted("url", http="http://e.invalid", at_limit=BASE + "a" * (2000 - len(BASE)), absent=None),
    *_refused(
        "url",
        "url",
        over_limit=BASE + "a" * (2001 - len(BASE)),
        ftp="ftp://e.invalid",
        empty="",
    ),
    *_accepted(
        "symbols",
        none=(),
        special=("US30#", "A.B", "A_B", "A-B"),
        thirty_two=("A" * 32,),
        fifty=("EURUSD",) * 50,
        null_word=("NULL", "null"),
    ),
    *_refused(
        "symbols",
        "symbols",
        thirty_three=("A" * 33,),
        fifty_one=("EURUSD",) * 51,
        empty=("",),
        sentence=("buy now",),
        comma=("A,B",),
        newline=("A\nB",),
        quote=('A"B',),
        brace=("{A}",),
        backslash=("A\\B",),
        accent=("É",),
        second_element=("EURUSD", "buy now"),
    ),
    *_accepted("title", at_limit="t" * 500, empty="", absent=None),
    *_refused("title", "title", over_limit="t" * 501),
    *_accepted("external_ref", one="r", at_limit="r" * 300, absent=None),
    *_refused("external_ref", "external_ref", empty="", over_limit="r" * 301),
    *_accepted("language", two="fr", eight="a" * 8),
    *_refused("language", "language", one="f", nine="a" * 9),
    *_accepted("body", empty="", accents="é\n€ 😀", at_limit="x" * 100_000, four_bytes="😀" * 100_000),
    *_refused("body", "body", over_limit="x" * 100_001),
    *_refused("content_sha256", "content_sha256", upper="A" * 64, short="a" * 63),
    *_refused("content_sha256", "digest", of_another_content="a" * 64),
)
