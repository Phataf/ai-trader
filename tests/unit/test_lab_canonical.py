"""Forme canonique non signée du laboratoire : octets exacts figés (vecteurs de référence), identité avec la forme du
noyau sans flottant, refus des flottants non finis, ``-0.0`` normalisé. Un changement de ``repr`` d'une version de
Python ferait échouer ces tests."""

from __future__ import annotations

import hashlib
import math
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest

from traderia.core.signing import CanonicalizationError, canonical_json
from traderia.lab.registry.canonical import spec_digest, unsigned_canonical_json, unsigned_sha256

GOLDEN: dict[str, tuple[Any, bytes]] = {
    "int and float stay distinct": (
        {"b": 1, "a": 1.0, "c": 0.1, "d": -0.0, "e": 1e-07, "f": 123456789.125},
        b'{"a":1.0,"b":1,"c":0.1,"d":0.0,"e":1e-07,"f":123456789.125}',
    ),
    "nested": (
        {"z": [{"y": 2, "x": [1.5, True, None]}], "a": {"k": "v"}},
        b'{"a":{"k":"v"},"z":[{"x":[1.5,true,null],"y":2}]}',
    ),
    "NFC": ({"é": "café"}, '{"é":"café"}'.encode()),
    "decimal, uuid, date": (
        {
            "d": Decimal("1.2300"),
            "u": UUID("12345678-1234-5678-1234-567812345678"),
            "t": datetime(2026, 12, 7, 1, 2, 3, tzinfo=UTC),
        },
        b'{"d":"1.23","t":"2026-12-07T01:02:03.000000Z","u":"12345678-1234-5678-1234-567812345678"}',
    ),
}


@pytest.mark.parametrize("case", GOLDEN)
def test_golden_vectors_pin_the_exact_bytes(case: str) -> None:
    value, expected = GOLDEN[case]
    assert unsigned_canonical_json(value) == expected
    assert unsigned_sha256(value) == hashlib.sha256(expected).hexdigest()


FLOAT_FREE: tuple[Any, ...] = (
    {"z": [{"y": 2, "x": [True, None]}], "a": {}},
    GOLDEN["NFC"][0],
    GOLDEN["decimal, uuid, date"][0],
)


@pytest.mark.parametrize("value", FLOAT_FREE)
def test_without_floats_it_is_the_core_canonical_form(value: Any) -> None:
    assert unsigned_canonical_json(value) == canonical_json(value)


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_non_finite_floats_are_refused(value: float) -> None:
    with pytest.raises(CanonicalizationError, match="non fini"):
        unsigned_canonical_json({"x": value})


def test_negative_zero_and_zero_have_one_form() -> None:
    assert unsigned_canonical_json([-0.0]) == unsigned_canonical_json([0.0]) == b"[0.0]"


def test_sets_are_sorted_and_key_order_is_irrelevant() -> None:
    assert unsigned_canonical_json({"s": frozenset({"b", "a"})}) == b'{"s":["a","b"]}'
    assert unsigned_canonical_json({"a": 1, "b": 2}) == unsigned_canonical_json({"b": 2, "a": 1})


def test_spec_digest_ignores_its_own_field() -> None:
    from pydantic import BaseModel  # noqa: PLC0415

    class Spec(BaseModel):
        alpha: float
        spec_sha256: str | None = None

    bare = Spec(alpha=0.05)
    assert spec_digest(bare) == spec_digest(bare.model_copy(update={"spec_sha256": "a" * 64}))
    assert spec_digest(bare) == hashlib.sha256(b'{"alpha":0.05}').hexdigest()
