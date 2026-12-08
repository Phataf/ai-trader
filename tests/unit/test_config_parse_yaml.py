"""``parse_yaml`` est l'analyse de ``read_yaml`` sur un texte déjà lu : mêmes valeurs, mêmes refus."""

from __future__ import annotations

from pathlib import Path

import pytest

from traderia.config.loading import ConfigError, parse_yaml, read_yaml

ROOT = Path(__file__).resolve().parents[2]
SHIPPED = sorted(p for p in (ROOT / "config").rglob("*.yaml") if p.is_file())


@pytest.mark.parametrize("path", SHIPPED, ids=lambda p: str(p.relative_to(ROOT)))
def test_parse_yaml_gives_read_yaml_values_for_every_shipped_config(path: Path) -> None:
    try:
        expected = read_yaml(path)
    except ConfigError as exc:
        with pytest.raises(ConfigError) as caught:
            parse_yaml(path.read_text(encoding="utf-8"), origin=str(path))
        assert str(caught.value) == str(exc)
        return
    assert parse_yaml(path.read_text(encoding="utf-8"), origin=str(path)) == expected


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("a: 1\na: 2\n", "clé en double"),
        ("a: [\n", "YAML invalide"),
        ("- 1\n", "correspondance"),
        ("", "correspondance"),
    ],
)
def test_parse_yaml_and_read_yaml_refuse_alike(tmp_path: Path, text: str, reason: str) -> None:
    path = tmp_path / "c.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match=reason) as by_path:
        read_yaml(path)
    with pytest.raises(ConfigError, match=reason) as by_text:
        parse_yaml(text, origin=str(path))
    assert str(by_path.value) == str(by_text.value)


def test_read_yaml_still_refuses_an_unreadable_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="illisible"):
        read_yaml(tmp_path / "absent.yaml")
