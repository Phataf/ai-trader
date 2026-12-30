"""Preuve de l'artefact du gardien : la marque des sources et le manifeste qui lie un binaire à elles.

Aucun binaire réel ici : le compilateur n'est jamais lancé, et le « binaire » des tests est un fichier quelconque.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from scripts import guardian_artifact as artifact

from tests.unit.test_mql5_guardian_source import EXPERT, MQL5, SELF_TEST

pytestmark = pytest.mark.unit

COMMIT = "1" * 40
GOOD_LOG = (
    "Guardian.mq5 : information: compiling\r\nResult: 0 errors, 0 warnings, 812 ms elapsed, cpu='X64 Regular'\r\n"
)


@pytest.fixture
def bench(tmp_path: Path) -> Path:
    """Un dossier de compilation : sources, binaire, journal et compilateur factices."""
    shutil.copytree(MQL5, tmp_path / "mql5")
    (tmp_path / "Guardian.ex5").write_bytes(b"binary")
    (tmp_path / "compiler.exe").write_bytes(b"compiler")
    (tmp_path / "compilation.log").write_text(GOOD_LOG, encoding="utf-16", newline="")
    return tmp_path


def build(bench: Path, *extra: str) -> int:
    return artifact.main(
        [
            "manifest",
            *("--mql5", str(bench / "mql5")),
            *("--binary", str(bench / "Guardian.ex5")),
            *("--log", str(bench / "compilation.log")),
            *("--compiler", str(bench / "compiler.exe")),
            *("--compiler-version", "5.0.0.6410"),
            *("--commit", COMMIT),
            *("--purpose", "TRIAL"),
            *("--out", str(bench / "manifest.json")),
            *extra,
        ]
    )


def verify(bench: Path) -> int:
    return artifact.main(
        [
            "verify",
            *("--mql5", str(bench / "mql5")),
            *("--binary", str(bench / "Guardian.ex5")),
            *("--manifest", str(bench / "manifest.json")),
        ]
    )


def rewrite(path: Path, old: bytes, new: bytes) -> None:
    data = path.read_bytes()
    assert old in data
    path.write_bytes(data.replace(old, new, 1))


def test_the_mark_covers_the_five_sources_of_the_expert_and_not_the_self_test() -> None:
    names = {path.name for path in artifact.expert_sources(MQL5)}
    assert names == {"Guardian.mq5", "Protocol.mqh", "LockRule.mqh", "LeaseRule.mqh", "QuotaRule.mqh"}
    assert SELF_TEST.name not in names and EXPERT.name in names


@pytest.mark.parametrize("name", ["Guardian.mq5", "Protocol.mqh", "LockRule.mqh", "LeaseRule.mqh", "QuotaRule.mqh"])
def test_one_changed_byte_of_any_source_changes_the_mark(bench: Path, name: str) -> None:
    before = artifact.source_mark(bench / "mql5")
    path = next((bench / "mql5").rglob(name))
    path.write_bytes(path.read_bytes() + b"\r\n")
    assert artifact.source_mark(bench / "mql5") != before
    assert artifact.main(["check", "--mql5", str(bench / "mql5")]) == 1


def test_line_endings_do_not_change_the_mark_and_neither_does_the_mark_itself(bench: Path) -> None:
    """Git rend ces fichiers en LF ou en CRLF selon le poste ; la marque ne peut pas se contenir elle-même."""
    root = bench / "mql5"
    before = artifact.source_mark(root)
    for path in artifact.expert_sources(root):
        path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n"))
    assert artifact.source_mark(root) == before
    for path in artifact.expert_sources(root):
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    assert artifact.source_mark(root) == before
    rewrite(root / "Experts" / "TraderIA" / "Guardian.mq5", artifact.declared_mark(root).encode(), b"0" * 64)
    assert artifact.source_mark(root) == before
    assert artifact.main(["check", "--mql5", str(root)]) == 1


def test_a_source_without_exactly_one_mark_is_refused(bench: Path) -> None:
    root = bench / "mql5"
    line = f'#define SOURCE_MARK "{artifact.declared_mark(root)}"'.encode()
    rewrite(root / "Experts" / "TraderIA" / "Guardian.mq5", line, line + b"\n" + line)
    with pytest.raises(artifact.ArtifactRefusedError):
        artifact.source_mark(root)


def test_the_manifest_links_the_binary_to_its_sources(bench: Path) -> None:
    assert build(bench) == 0
    manifest = json.loads((bench / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["purpose"] == "TRIAL"
    assert manifest["ea_version"] == "0.4.0"
    assert manifest["source_mark"] == artifact.source_mark(bench / "mql5")
    assert manifest["commit"] == COMMIT
    assert manifest["binary"] == {
        "name": "Guardian.ex5",
        "size": 6,
        "sha256": artifact.sha256(bench / "Guardian.ex5"),
    }
    assert set(manifest["sources"]) == {
        p.relative_to(bench / "mql5").as_posix() for p in artifact.expert_sources(bench / "mql5")
    }
    assert str(bench) not in json.dumps(manifest)  # aucun chemin du poste
    assert verify(bench) == 0


@pytest.mark.parametrize(
    ("name", "content"),
    [
        pytest.param("Guardian.ex5", b"other binary", id="other binary"),
        pytest.param("mql5/Include/TraderIA/LockRule.mqh", b"// changed\r\n", id="other source"),
    ],
)
def test_another_binary_or_source_does_not_match_the_manifest(bench: Path, name: str, content: bytes) -> None:
    assert build(bench) == 0
    (bench / name).write_bytes(content)
    assert verify(bench) == 1


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("Result: 1 errors, 0 warnings, 1 ms elapsed\r\n", id="error"),
        pytest.param("Result: 0 errors, 1 warnings, 1 ms elapsed\r\n", id="warning"),
        pytest.param("Result: 10 errors, 0 warnings\r\n", id="ten errors"),
        pytest.param("compiling\r\n", id="no result"),
        pytest.param(GOOD_LOG + "Result: 1 errors, 0 warnings\r\n", id="one good, one bad"),
        pytest.param("", id="empty"),
    ],
)
def test_a_compilation_that_is_not_clean_gives_no_manifest(bench: Path, text: str) -> None:
    (bench / "compilation.log").write_text(text, encoding="utf-16", newline="")
    assert build(bench) == 1
    assert not (bench / "manifest.json").exists()


def test_a_source_with_a_stale_mark_gives_no_manifest(bench: Path) -> None:
    path = bench / "mql5" / "Include" / "TraderIA" / "Protocol.mqh"
    path.write_bytes(path.read_bytes() + b"\r\n")
    assert build(bench) == 1
    assert not (bench / "manifest.json").exists()


def test_a_manifest_is_never_overwritten(bench: Path) -> None:
    assert build(bench) == 0
    before = (bench / "manifest.json").read_bytes()
    assert build(bench) == 1
    assert (bench / "manifest.json").read_bytes() == before


@pytest.mark.parametrize("commit", ["abc", "1" * 39, "G" * 40])
def test_a_commit_is_named_in_full(bench: Path, commit: str) -> None:
    assert build(bench, "--commit", commit) == 1
