"""Sonde de l'expérience S2 (coffre-fort sous un compte Windows) : étapes 1, 2, 3 et 7 du runbook.

Usage : ``uv run python scripts/s2_vault_probe.py [--out FICHIER.json]``.

La sonde écrit puis relit une valeur factice sans valeur (``traderia-s2-canary`` suivie d'un aléa), une fois par
``keyring`` (Gestionnaire d'identification) et une fois par DPAPI direct dans un répertoire temporaire, puis efface
tout. La preuve JSON ne contient aucune valeur : seulement des booléens, des noms de mécanisme, l'identité du compte
et la session Windows. Les étapes 4 à 6 (autre compte, redémarrage, changement de mot de passe) exigent l'accord du
propriétaire et ne sont pas faites ici.
"""

from __future__ import annotations

import argparse
import ctypes
import getpass
import hashlib
import json
import os
import platform
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from traderia.core.ports import SecretValue
from traderia.vault import DpapiFileSecretStore, KeyringSecretStore, SecretNotFoundError

TEST_SERVICE = "traderia-s2-probe"
SECRET_NAME = "s2.canary"  # noqa: S105 - nom de secret de test, pas une valeur


def windows_session_id() -> int | None:
    if sys.platform != "win32":
        return None
    session = ctypes.c_ulong()
    kernel32 = ctypes.WinDLL("kernel32")  # type: ignore[attr-defined,unused-ignore]
    if not kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session)):
        return None
    return int(session.value)


def keyring_step(canary: str) -> dict[str, Any]:
    if not KeyringSecretStore.usable():
        return {"usable": False}
    result: dict[str, Any] = {"backend": KeyringSecretStore.backend_name(), "usable": True}
    store = KeyringSecretStore(service=TEST_SERVICE)
    try:
        store.set(SECRET_NAME, SecretValue(canary))
        result["read_back_identical"] = store.get(SECRET_NAME).reveal() == canary
    finally:
        store.delete(SECRET_NAME)
    result["erased"] = not store.exists(SECRET_NAME)
    return result


def dpapi_step(canary: str) -> dict[str, Any]:
    result: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="traderia-s2-") as tmp:
        store = DpapiFileSecretStore(Path(tmp) / "vault")
        store.set(SECRET_NAME, SecretValue(canary))
        blob_path = Path(tmp) / "vault" / f"{SECRET_NAME}.dpapi"
        result["plaintext_absent_from_file"] = canary.encode() not in blob_path.read_bytes()
        result["read_back_identical"] = DpapiFileSecretStore(Path(tmp) / "vault").get(SECRET_NAME).reveal() == canary
        if sys.platform == "win32":
            acl = subprocess.run(  # noqa: S603 - commande fixe, chemin créé par la sonde
                ["icacls", str(blob_path)],  # noqa: S607
                capture_output=True,
                encoding="oem",
                errors="replace",
                check=False,
            )
            lines = (line.strip().removeprefix(str(blob_path)).strip() for line in (acl.stdout or "").splitlines())
            node = platform.node()
            result["ntfs_acl"] = [line.replace(node, "<machine>") for line in lines if line and ":" in line[:-1]]
        store.delete(SECRET_NAME)
        try:
            store.get(SECRET_NAME)
            result["erased"] = False
        except SecretNotFoundError:
            result["erased"] = True
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()
    canary = "traderia-s2-canary-" + secrets.token_hex(8)  # valeur factice, jamais écrite dans la preuve
    evidence: dict[str, Any] = {
        "experiment": "S2",
        "steps_covered": [1, 2, 3, 7],
        "steps_pending_owner_authorization": [4, 5, 6],
        "machine_sha256_12": hashlib.sha256(platform.node().encode()).hexdigest()[:12],
        "os": platform.platform(),
        "python": platform.python_version(),
        "account": getpass.getuser(),
        "windows_session_id": windows_session_id(),
        "data_origin": "LOCAL_EXPERIMENT",
        "keyring": keyring_step(canary),
        "dpapi_direct": dpapi_step(canary),
    }
    text = json.dumps(evidence, indent=2, ensure_ascii=False)
    if canary in text:  # la preuve ne contient jamais la valeur factice
        raise SystemExit("valeur factice présente dans la preuve : abandon")
    if args.out is not None:
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)
    ok = all(
        step.get("read_back_identical") and step.get("erased")
        for step in (evidence["keyring"], evidence["dpapi_direct"])
        if step.get("usable", True)
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
