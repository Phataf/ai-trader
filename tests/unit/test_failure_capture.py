"""La conservation des échecs fonctionne et n'écrit aucun secret (anomalie « échec intermittent »)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
FAKE = "ghp_" + "Z" * 36  # jeton GitHub factice : motif reconnu par le filtre


def test_a_failing_test_leaves_a_redacted_json_record(tmp_path: Path) -> None:
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (tmp_path / "test_sample.py").write_text(
        "def test_lock():\n"
        f"    token = {FAKE!r}\n"
        "    try:\n"
        "        raise PermissionError(13, 'locked by another process', 'x.head')\n"
        "    except PermissionError as exc:\n"
        "        raise TimeoutError('verrou non obtenu ' + token) from exc\n",
        encoding="utf-8",
    )
    out = tmp_path / "artifacts"
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "pytest", "-q", "-p", "tests.failure_capture", "-c", str(tmp_path / "pytest.ini"),
         str(tmp_path / "test_sample.py")],
        cwd=REPO,
        env={**os.environ, "TRADERIA_TEST_ARTIFACTS": str(out)},
        capture_output=True,
        text=True,
        check=False,
    )  # fmt: skip
    assert result.returncode == 1, result.stdout
    [record_file] = list(out.glob("*.json"))
    text = record_file.read_text(encoding="utf-8")
    assert FAKE not in text
    record = json.loads(text)
    assert record["nodeid"].endswith("test_lock") and record["phase"] == "call"
    types = [e["type"] for e in record["exceptions"]]
    assert types == ["builtins.TimeoutError", "builtins.PermissionError"]
    assert record["exceptions"][1]["errno"] == 13
    assert {"platform", "python", "pid", "ppid", "cpu_count"} <= set(record["environment"])
