"""Preuve de l'artefact du gardien MQL5 : quelle source a donné quel binaire (ADR 0051 ; décision du 2026-12-21).

La version déclarée (``EA_VERSION``) ne suffit pas : deux sources différentes peuvent porter la même. Deux preuves
s'ajoutent, sans aucun champ de contrat.

- **Marque de source** : SHA-256 des cinq fichiers de l'Expert (``Guardian.mq5`` et ses quatre inclusions), écrite dans
  ``#define SOURCE_MARK``, donc dans le binaire, et publiée par le gardien à son départ. Elle se calcule sur un contenu
  ramené en LF (Git rend ces fichiers en CRLF ou en LF selon le poste), sa propre valeur remplacée par des zéros.
- **Manifeste** : écrit une fois après une compilation sans erreur ni avertissement. Il lie l'empreinte du binaire à
  celles des sources, du compilateur et du journal. Il ne contient aucun chemin du poste.

Commandes : ``python -m scripts.guardian_artifact mark | check | manifest | verify``. Bibliothèque standard seulement ;
cet outil ne lance aucun compilateur ni aucun terminal, et ne modifie aucune source.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final

MQL5: Final = Path(__file__).resolve().parents[1] / "mql5"
EXPERT: Final = "Experts/TraderIA/Guardian.mq5"
EXPERT_SOURCES: Final = (
    EXPERT,
    "Include/TraderIA/LeaseRule.mqh",
    "Include/TraderIA/LockRule.mqh",
    "Include/TraderIA/Protocol.mqh",
    "Include/TraderIA/QuotaRule.mqh",
)
MARK_LINE: Final = re.compile(rb'(?m)^#define SOURCE_MARK "([0-9a-f]{64})"')
VERSION_LINE: Final = re.compile(rb'(?m)^#define EA_VERSION "([^"]+)"')
RESULT_LINE: Final = re.compile(r"\b(\d+) errors?, (\d+) warnings?\b")
BLANK: Final = b"0" * 64


class ArtifactRefusedError(Exception):
    """La preuve ne peut pas être établie."""


def expert_sources(root: Path) -> list[Path]:
    return [root / name for name in EXPERT_SOURCES]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _normalised(path: Path) -> bytes:
    return path.read_bytes().replace(b"\r\n", b"\n")


def _expert(root: Path) -> tuple[bytes, re.Match[bytes]]:
    """Le source de l'Expert et sa marque, qui doit y être une fois exactement."""
    content = _normalised(root / EXPERT)
    found = list(MARK_LINE.finditer(content))
    if len(found) != 1:
        raise ArtifactRefusedError("SOURCE_MARK absente ou répétée")
    return content, found[0]


def declared_mark(root: Path) -> str:
    return _expert(root)[1].group(1).decode("ascii")


def source_mark(root: Path) -> str:
    """Empreinte des cinq fichiers : pour chacun, son nom, sa longueur et son contenu, dans l'ordre des noms."""
    content, mark = _expert(root)
    digest = hashlib.sha256()
    for name in EXPERT_SOURCES:
        body = content[: mark.start(1)] + BLANK + content[mark.end(1) :] if name == EXPERT else _normalised(root / name)
        digest.update(f"{name}\n{len(body)}\n".encode("ascii"))
        digest.update(body)
    return digest.hexdigest()


def _checked_mark(root: Path) -> str:
    mark = source_mark(root)
    if declared_mark(root) != mark:
        raise ArtifactRefusedError(f"SOURCE_MARK périmée ; valeur attendue : {mark}")
    return mark


def _log_text(path: Path) -> str:
    """MetaEditor écrit son journal en UTF-16 ; tout autre codage est lu en UTF-8."""
    data = path.read_bytes()
    encoding = "utf-16" if data[:2] in {b"\xff\xfe", b"\xfe\xff"} else "utf-8-sig"
    return data.decode(encoding, errors="strict")


def _clean_log(path: Path) -> None:
    results = RESULT_LINE.findall(_log_text(path))
    if not results or any(int(errors) or int(warnings) for errors, warnings in results):
        raise ArtifactRefusedError("compilation absente du journal, ou avec erreur ou avertissement")


def _binary(path: Path) -> dict[str, Any]:
    return {"name": path.name, "size": path.stat().st_size, "sha256": sha256(path)}


def _sources(root: Path) -> dict[str, dict[str, str]]:
    return {
        name: {
            "sha256": sha256(root / name),
            "sha256_lf": hashlib.sha256(_normalised(root / name)).hexdigest(),
        }
        for name in EXPERT_SOURCES
    }


def build_manifest(options: argparse.Namespace) -> dict[str, Any]:
    if not re.fullmatch(r"[0-9a-f]{40}", options.commit):
        raise ArtifactRefusedError("commit attendu en 40 caractères hexadécimaux")
    mark = _checked_mark(options.mql5)
    _clean_log(options.log)
    version = VERSION_LINE.search(_normalised(options.mql5 / EXPERT))
    if version is None:
        raise ArtifactRefusedError("EA_VERSION absente")
    return {
        "purpose": options.purpose,
        "ea_version": version.group(1).decode("ascii"),
        "source_mark": mark,
        "commit": options.commit,
        "binary": _binary(options.binary),
        "sources": _sources(options.mql5),
        "compiler": {"version": options.compiler_version, "sha256": sha256(options.compiler)},
        "log_sha256": sha256(options.log),
    }


def _write_new(path: Path, manifest: dict[str, Any]) -> None:
    """Création exclusive : un manifeste existant n'est jamais réécrit."""
    try:
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(manifest, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    except FileExistsError:
        raise ArtifactRefusedError("le manifeste existe déjà") from None


def _verify(options: argparse.Namespace) -> None:
    manifest = json.loads(options.manifest.read_text(encoding="utf-8"))
    if manifest["binary"]["sha256"] != sha256(options.binary):
        raise ArtifactRefusedError("ce binaire n'est pas celui du manifeste")
    lf = {name: source["sha256_lf"] for name, source in manifest["sources"].items()}
    if lf != {name: source["sha256_lf"] for name, source in _sources(options.mql5).items()}:
        raise ArtifactRefusedError("ces sources ne sont pas celles du manifeste")
    if manifest["source_mark"] != _checked_mark(options.mql5):
        raise ArtifactRefusedError("la marque des sources n'est pas celle du manifeste")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m scripts.guardian_artifact", description=(__doc__ or "")[:120])
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("mark", "check", "manifest", "verify"):
        command = commands.add_parser(name)
        command.add_argument("--mql5", type=Path, default=MQL5, help="dossier mql5/ des sources")
        if name in {"manifest", "verify"}:
            command.add_argument("--binary", type=Path, required=True)
        if name == "verify":
            command.add_argument("--manifest", type=Path, required=True)
        if name == "manifest":
            command.add_argument("--log", type=Path, required=True)
            command.add_argument("--compiler", type=Path, required=True)
            command.add_argument("--compiler-version", required=True)
            command.add_argument("--commit", required=True)
            command.add_argument("--purpose", choices=("TRIAL", "QUALIFICATION"), required=True)
            command.add_argument("--out", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    options = _parser().parse_args(argv)
    try:
        if options.command == "mark":
            print(source_mark(options.mql5))
        elif options.command == "check":
            print(_checked_mark(options.mql5))
        elif options.command == "manifest":
            manifest = build_manifest(options)
            _write_new(options.out, manifest)
            print(sha256(options.out))
        else:
            _verify(options)
            print("conforme")
    except ArtifactRefusedError as refused:
        print(f"refus : {refused}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
