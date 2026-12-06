"""Journal chaîné en ajout seul (jalon 1.1, étapes 5 et 7) : persistance, intégrité, écriture interrompue,
concurrence entre processus."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Sequence
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from traderia.storage.chained_log import TOMBSTONE_KIND, ChainedLog, ChainIntegrityError, MigratedLogError

REPO = Path(__file__).resolve().parents[2]


def body(i: int) -> dict[str, Any]:
    return {"kind": "test", "n": i}


def filled(path: Path, n: int = 5) -> ChainedLog:
    log = ChainedLog(path)
    for i in range(n):
        log.append(partial(lambda i, _records: body(i), i))
    return log


def lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines(keepends=True)


def test_records_survive_a_restart(tmp_path: Path) -> None:
    filled(tmp_path / "log.jsonl")
    records = ChainedLog(tmp_path / "log.jsonl").read()  # nouvelle instance : « redémarrage »
    assert [r.seq for r in records] == [0, 1, 2, 3, 4]
    assert [r.body["n"] for r in records] == [0, 1, 2, 3, 4]
    assert records[1].prev == records[0].hash


def test_builder_sees_current_records_and_can_refuse_atomically(tmp_path: Path) -> None:
    log = filled(tmp_path / "log.jsonl", 2)

    def refuse(records: Sequence[Any]) -> dict[str, Any]:
        assert len(records) == 2
        raise ValueError("refusé")

    with pytest.raises(ValueError, match="refusé"):
        log.append(refuse)
    assert len(log.read()) == 2


@pytest.mark.parametrize("tamper", ["modify", "delete_middle", "swap", "insert", "truncate_last"])
def test_any_tampering_is_detected(tmp_path: Path, tamper: str) -> None:
    path = tmp_path / "log.jsonl"
    filled(path)
    content = lines(path)
    if tamper == "modify":
        record = json.loads(content[2])
        record["body"]["n"] = 99
        content[2] = json.dumps(record) + "\n"
    elif tamper == "delete_middle":
        del content[2]
    elif tamper == "swap":
        content[1], content[2] = content[2], content[1]
    elif tamper == "insert":
        content.insert(3, content[1])
    elif tamper == "truncate_last":
        content = content[:-2]  # deux lignes de moins : l'ancre de tête le voit
    path.write_text("".join(content), encoding="utf-8")
    with pytest.raises(ChainIntegrityError):
        ChainedLog(path).read()


def test_missing_head_anchor_is_detected(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    filled(path)
    path.with_name(path.name + ".head").unlink()
    with pytest.raises(ChainIntegrityError, match="ancre"):
        ChainedLog(path).read()


def test_torn_last_line_is_an_unacknowledged_write_and_is_discarded(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    log = filled(path, 3)
    with path.open("ab") as handle:
        handle.write(b'{"seq": 3, "prev": "ab')  # arrêt brutal pendant l'écriture : aucun saut de ligne
    assert len(log.read()) == 3
    log.append(lambda _r: body(3))
    records = log.read()
    assert [r.seq for r in records] == [0, 1, 2, 3] and records[3].body["n"] == 3


def test_concurrent_processes_never_fork_the_chain(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    script = (
        "import sys; from pathlib import Path; from traderia.storage.chained_log import ChainedLog\n"
        "log = ChainedLog(Path(sys.argv[1]))\n"
        "for i in range(25): log.append(lambda r, i=i: {'worker': sys.argv[2], 'i': i})\n"
    )
    procs = [
        subprocess.Popen([sys.executable, "-c", script, str(path), str(w)], cwd=REPO)  # noqa: S603
        for w in range(4)
    ]
    assert all(p.wait(timeout=120) == 0 for p in procs)
    records = ChainedLog(path).read()
    assert [r.seq for r in records] == list(range(100))
    assert {(r.body["worker"], r.body["i"]) for r in records} == {(str(w), i) for w in range(4) for i in range(25)}


def test_lagging_head_anchor_is_tolerated_and_caught_up(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    log = filled(path, 2)
    head = path.with_name(path.name + ".head")
    stale = head.read_bytes()
    log.append(lambda _r: body(2))
    log.append(lambda _r: body(3))
    head.write_bytes(stale)  # ancre restée deux ajouts en arrière (écriture empêchée)
    assert len(log.read()) == 4
    log.append(lambda _r: body(4))
    assert json.loads(head.read_bytes())["seq"] == 4


def _flaky_replace(monkeypatch: pytest.MonkeyPatch, failures: int | None) -> list[int]:
    """``os.replace`` refusé ``failures`` fois (None : toujours), comme quand un antivirus tient la cible."""
    calls = [0]
    real = os.replace

    def replace(src: str, dst: object) -> None:
        calls[0] += 1
        if failures is None or calls[0] <= failures:
            raise PermissionError(13, "Accès refusé", str(dst))
        real(src, dst)  # type: ignore[arg-type]

    monkeypatch.setattr("traderia.storage.chained_log.os.replace", replace)
    monkeypatch.setattr("traderia.storage.chained_log.time.sleep", lambda _s: None)
    return calls


def test_transient_replace_failures_are_retried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "log.jsonl"
    log = filled(path, 1)
    calls = _flaky_replace(monkeypatch, failures=3)
    log.append(lambda _r: body(1))
    assert calls[0] == 4
    assert json.loads(path.with_name(path.name + ".head").read_bytes())["seq"] == 1


def test_persistent_replace_failure_never_loses_a_confirmed_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "log.jsonl"
    log = filled(path, 2)
    _flaky_replace(monkeypatch, failures=None)
    record = log.append(lambda _r: body(2))  # confirmé : la ligne est durable même si l'ancre n'a pas suivi
    assert record.seq == 2
    leftovers = [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == [], "aucun fichier temporaire abandonné"
    monkeypatch.undo()
    assert [r.seq for r in ChainedLog(path).read()] == [0, 1, 2]
    log.append(lambda _r: body(3))
    assert json.loads(path.with_name(path.name + ".head").read_bytes())["seq"] == 3


def test_a_final_migration_record_retires_the_log_even_without_its_marker(tmp_path: Path) -> None:
    """ADR 0033 : le marqueur local n'est qu'une des protections ; l'enregistrement final chaîné suffit seul."""
    log = filled(tmp_path / "registry.jsonl", 3)
    log.append(lambda _: {"kind": TOMBSTONE_KIND, "migrated_to": "pg:document_registry:x", "head": None})
    assert not log.migrated_marker.exists()
    with pytest.raises(MigratedLogError):
        ChainedLog(log.path).read()
    with pytest.raises(MigratedLogError):
        ChainedLog(log.path, allow_migrated=True).append(lambda _: {"n": 9})
    assert len(ChainedLog(log.path, allow_migrated=True).read()) == 4  # relecture d'audit seulement
    # Une ligne écrite à la main après l'enregistrement final, même bien chaînée, est une altération.
    last = ChainedLog(log.path, allow_migrated=True).read()[-1]
    from traderia.storage.chained_log import record_hash  # noqa: PLC0415

    body = {"n": 10}
    line = {"seq": last.seq + 1, "prev": last.hash, "body": body, "hash": record_hash(last.seq + 1, last.hash, body)}
    with log.path.open("ab") as handle:
        handle.write(json.dumps(line).encode() + b"\n")
    with pytest.raises(ChainIntegrityError, match="après la migration"):
        ChainedLog(log.path, allow_migrated=True).read()
