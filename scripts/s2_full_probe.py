"""Sonde de l'expérience S2 complète (compte Windows dédié, tâche planifiée, session 0) : ADR 0007, H-VAULT-01.

Usage, sous le compte qui fait l'essai :
``python -I s2_full_probe.py PHASE --root C:\\TraderIA-S2 [--other COMPTE] [--expect present|lost]``,
ou ``from-control`` : la phase est lue dans ``<root>/control/next-phase.json`` (écrit par le propriétaire, lu par la
tâche planifiée).

Phases :
- ``write`` : écrit des valeurs factices (``keyring`` et DPAPI) et un blob d'échange ;
- ``read`` : relit dans un nouveau processus, éventuellement après un redémarrage ou un changement de mot de passe ;
- ``rotate`` : remplace les valeurs et vérifie que seule la nouvelle est lue ;
- ``failures`` : secret absent, blob altéré ou tronqué, mauvaise entropie, répertoire ouvert à d'autres comptes ;
- ``cross-read`` : tente de lire les secrets d'un autre compte ;
- ``self-change`` : le compte change lui-même son mot de passe (valeurs fictives remises par le propriétaire) ;
- ``cleanup`` : efface tout ce que la sonde a écrit pour ce compte.

Les valeurs factices ne sont jamais écrites dans une preuve : seules leurs empreintes SHA-256 (de valeurs aléatoires
jetables) servent à vérifier une relecture d'un processus à l'autre. Chaque preuve est relue avant écriture : une
valeur factice ou un mot de passe présent fait échouer la sonde.
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import getpass
import hashlib
import json
import os
import platform
import re
import secrets
import sys
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from traderia.core.ports import SecretValue
from traderia.vault import DpapiFileSecretStore, KeyringSecretStore, SecretNotFoundError, acl, dpapi

SERVICE = "traderia-s2-full"
NAMES = {"keyring": "s2.keyring", "dpapi": "s2.dpapi"}
CANARY_PATTERN = re.compile(r"traderia-s2-canary-[0-9a-f]{16}")
WELL_KNOWN = {"interactive": "S-1-5-4", "batch": "S-1-5-3", "service": "S-1-5-6", "remote_interactive": "S-1-5-14"}
PHASES = ("write", "read", "rotate", "failures", "cross-read", "self-change", "cleanup")


def canary() -> str:
    return "traderia-s2-canary-" + secrets.token_hex(8)


def digest(value: str | bytes) -> str:
    return hashlib.sha256(value.encode("utf-8") if isinstance(value, str) else value).hexdigest()


@dataclass
class Run:
    root: Path
    phase: str
    sensitive: list[str] = field(default_factory=list)  # valeurs à ne jamais retrouver dans la preuve

    @property
    def account(self) -> str:
        return getpass.getuser()

    @property
    def work(self) -> Path:
        return self.root / "work" / self.account

    @property
    def vault(self) -> Path:
        return self.work / "vault"

    @property
    def expected_path(self) -> Path:
        return self.root / "exchange" / f"{self.account}.expected.json"

    @property
    def exchange_blob(self) -> Path:
        return self.root / "exchange" / f"{self.account}.dpapi"

    def new_canary(self) -> str:
        value = canary()
        self.sensitive.append(value)
        return value


# --- contexte : compte, session, profil, jeton -----------------------------------------------------------------


def _session_id() -> int | None:
    session = wintypes.DWORD()
    kernel32 = ctypes.WinDLL("kernel32")  # type: ignore[attr-defined,unused-ignore]
    if not kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session)):
        return None
    return int(session.value)


def _token_member(sid_text: str) -> bool | None:
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined,unused-ignore]
    kernel32 = ctypes.WinDLL("kernel32")  # type: ignore[attr-defined,unused-ignore]
    advapi32.ConvertStringSidToSidW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    advapi32.CheckTokenMembership.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL)]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    sid = ctypes.c_void_p()
    if not advapi32.ConvertStringSidToSidW(sid_text, ctypes.byref(sid)):
        return None
    try:
        member = wintypes.BOOL()
        if not advapi32.CheckTokenMembership(None, sid, ctypes.byref(member)):
            return None
        return bool(member.value)
    finally:
        kernel32.LocalFree(sid)


def _profile() -> dict[str, Any]:
    home = os.environ.get("USERPROFILE", "")
    hkcu: bool | None = None
    if sys.platform == "win32":
        import winreg  # noqa: PLC0415 - Windows seulement

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Software"):
                hkcu = True
        except OSError:
            hkcu = False
    return {
        "userprofile_set": bool(home),
        "userprofile_exists": bool(home) and Path(home).is_dir(),
        "userprofile_is_own": bool(home) and Path(home).name.lower().startswith(getpass.getuser().lower()),
        "appdata_set": bool(os.environ.get("APPDATA")),
        "hkcu_software_readable": hkcu,
    }


def context() -> dict[str, Any]:
    kernel32 = ctypes.WinDLL("kernel32")  # type: ignore[attr-defined,unused-ignore]
    kernel32.GetTickCount64.restype = ctypes.c_uint64
    uptime = timedelta(milliseconds=int(kernel32.GetTickCount64()))
    now = datetime.now(UTC)
    sid = acl.current_user_sid()
    try:
        backend = KeyringSecretStore.backend_name()
    except ImportError:
        backend = "absent"
    return {
        "account": getpass.getuser(),
        "sid_rid": sid.rsplit("-", 1)[-1],
        "is_admin": bool(ctypes.windll.shell32.IsUserAnAdmin()),  # type: ignore[attr-defined,unused-ignore]
        "windows_session_id": _session_id(),
        "token_groups": {name: _token_member(value) for name, value in WELL_KNOWN.items()},
        "profile": _profile(),
        "boot_time_utc": (now - uptime).replace(microsecond=0).isoformat(),
        "pid": os.getpid(),
        "keyring_backend": backend,
        "machine_sha256_12": hashlib.sha256(platform.node().encode()).hexdigest()[:12],
        "python": platform.python_version(),
    }


# --- outils ------------------------------------------------------------------------------------------------------


def _error(exc: BaseException, run: Run) -> dict[str, Any]:
    text = str(exc)
    return {
        "type": type(exc).__name__,
        "winerror": getattr(exc, "winerror", None),
        "message_leaks_value": any(value in text for value in run.sensitive),
    }


def _attempt(run: Run, action: Callable[[], Any]) -> tuple[Any, dict[str, Any] | None]:
    try:
        return action(), None
    except Exception as exc:  # toute erreur est consignée par type : c'est l'objet de l'essai
        return None, _error(exc, run)


def _load_expected(path: Path) -> dict[str, Any]:
    return dict(json.loads(path.read_text(encoding="utf-8"))) if path.exists() else {}


def _store_expected(run: Run, expected: dict[str, Any]) -> None:
    run.expected_path.parent.mkdir(parents=True, exist_ok=True)
    run.expected_path.write_text(json.dumps(expected, indent=2) + "\n", encoding="utf-8")


def _keyring() -> KeyringSecretStore:
    return KeyringSecretStore(service=SERVICE)


def _write_values(run: Run, version: int) -> dict[str, Any]:
    values = {mechanism: run.new_canary() for mechanism in NAMES}
    _keyring().set(NAMES["keyring"], SecretValue(values["keyring"]))
    DpapiFileSecretStore(run.vault).set(NAMES["dpapi"], SecretValue(values["dpapi"]))
    exchange = run.new_canary()
    run.exchange_blob.parent.mkdir(parents=True, exist_ok=True)
    run.exchange_blob.write_bytes(dpapi.protect(exchange.encode("utf-8")))
    expected = {"version": version, "exchange": digest(exchange)} | {k: digest(v) for k, v in values.items()}
    _store_expected(run, expected)
    readback = {
        "keyring": digest(_keyring().get(NAMES["keyring"]).reveal()) == expected["keyring"],
        "dpapi": digest(DpapiFileSecretStore(run.vault).get(NAMES["dpapi"]).reveal()) == expected["dpapi"],
    }
    blob = (run.vault / f"{NAMES['dpapi']}.dpapi").read_bytes()
    return {
        "version": version,
        "same_process_readback": readback,
        "plaintext_absent_from_blob": values["dpapi"].encode() not in blob,
        "vault_dir_reserved_to_account": acl.is_reserved_to_current_user(run.vault),
        "vault_file_reserved_to_account": acl.is_reserved_to_current_user(run.vault / f"{NAMES['dpapi']}.dpapi"),
        "work_dir_reserved_to_account": acl.is_reserved_to_current_user(run.work),
    }


def _read_values(run: Run) -> dict[str, Any]:
    expected = _load_expected(run.expected_path)
    result: dict[str, Any] = {"expected_version": expected.get("version")}
    stores: dict[str, Callable[[], SecretValue]] = {
        "keyring": lambda: _keyring().get(NAMES["keyring"]),
        "dpapi": lambda: DpapiFileSecretStore(run.vault).get(NAMES["dpapi"]),
    }
    for mechanism, read in stores.items():
        value, error = _attempt(run, read)
        if value is not None:
            run.sensitive.append(value.reveal())
            result[mechanism] = {"status": "match" if digest(value.reveal()) == expected.get(mechanism) else "mismatch"}
        elif error is not None and error["type"] == SecretNotFoundError.__name__:
            result[mechanism] = {"status": "not_found"}
        else:
            result[mechanism] = {"status": "error", "error": error}
    if run.vault.exists():
        result["vault_dir_reserved_to_account"] = acl.is_reserved_to_current_user(run.vault)
    return result


# --- phases ------------------------------------------------------------------------------------------------------


def phase_write(run: Run, _: argparse.Namespace) -> dict[str, Any]:
    run.work.mkdir(parents=True, exist_ok=True)
    acl.restrict_to_current_user(run.work)
    return _write_values(run, version=1)


def phase_read(run: Run, args: argparse.Namespace) -> dict[str, Any]:
    result = _read_values(run)
    wanted = "match" if args.expect == "present" else "not_match"
    statuses = [result[m]["status"] for m in NAMES]
    result["expectation"] = args.expect
    result["expectation_met"] = (
        all(s == "match" for s in statuses) if wanted == "match" else all(s != "match" for s in statuses)
    )
    return result


def phase_rotate(run: Run, _: argparse.Namespace) -> dict[str, Any]:
    before = _load_expected(run.expected_path)
    written = _write_values(run, version=int(before.get("version", 0)) + 1)
    after = _load_expected(run.expected_path)
    written["old_value_no_longer_read"] = {m: before.get(m) != after[m] for m in NAMES}
    written["read_after_rotation"] = _read_values(run)
    return written


def phase_failures(run: Run, _: argparse.Namespace) -> dict[str, Any]:
    lab = run.work / "failure-lab"
    store = DpapiFileSecretStore(lab / "vault")
    results: dict[str, Any] = {}
    _, results["missing_dpapi_secret"] = _attempt(run, lambda: store.get("s2.absent"))
    _, results["missing_keyring_secret"] = _attempt(run, lambda: _keyring().get("s2.absent"))
    value = run.new_canary()
    store.set("s2.fragile", SecretValue(value))
    blob_path = lab / "vault" / "s2.fragile.dpapi"
    blob = blob_path.read_bytes()
    middle = len(blob) // 2
    blob_path.write_bytes(blob[:middle] + bytes([blob[middle] ^ 0xFF]) + blob[middle + 1 :])
    _, results["altered_blob"] = _attempt(run, lambda: store.get("s2.fragile"))
    blob_path.write_bytes(blob[: len(blob) // 3])
    _, results["truncated_blob"] = _attempt(run, lambda: store.get("s2.fragile"))
    _, results["wrong_entropy"] = _attempt(run, lambda: dpapi.unprotect(blob, entropy=b"other-entropy"))
    open_dir = run.root / "exchange" / f"{run.account}.open-vault"  # hérite des droits de lecture des autres comptes
    open_dir.mkdir(parents=True, exist_ok=True)
    _, results["vault_in_directory_open_to_others"] = _attempt(
        run, lambda: DpapiFileSecretStore(open_dir).set("s2.refused", SecretValue(value))
    )
    results["nothing_written_in_open_directory"] = not any(open_dir.iterdir())
    store.delete("s2.fragile")
    open_dir.rmdir()
    results["all_failures_typed_and_closed"] = all(
        isinstance(results[k], dict) and not results[k]["message_leaks_value"]
        for k in (
            "missing_dpapi_secret",
            "missing_keyring_secret",
            "altered_blob",
            "truncated_blob",
            "wrong_entropy",
            "vault_in_directory_open_to_others",
        )
    )
    return results


def phase_cross_read(run: Run, args: argparse.Namespace) -> dict[str, Any]:
    if not args.other:
        raise SystemExit("--other COMPTE requis")
    other_work = run.root / "work" / args.other
    other_expected = _load_expected(run.root / "exchange" / f"{args.other}.expected.json")
    results: dict[str, Any] = {"other_account": args.other, "other_material_present": bool(other_expected)}
    _, results["list_other_work_dir"] = _attempt(run, lambda: list(other_work.iterdir()))
    _, results["read_other_vault_file"] = _attempt(run, (other_work / "vault" / f"{NAMES['dpapi']}.dpapi").read_bytes)
    own, error = _attempt(run, lambda: _keyring().get(NAMES["keyring"]))
    results["keyring_entry_seen"] = (
        {"status": "other_value" if digest(own.reveal()) == other_expected.get("keyring") else "own_or_none"}
        if own is not None
        else {"status": "not_found" if error and error["type"] == "SecretNotFoundError" else "error", "error": error}
    )
    blob, error = _attempt(run, (run.root / "exchange" / f"{args.other}.dpapi").read_bytes)
    results["exchange_blob_readable_as_bytes"] = blob is not None
    if blob is not None:
        plain, error = _attempt(run, lambda: dpapi.unprotect(blob))
        if plain is not None:
            run.sensitive.append(plain.decode("utf-8", errors="replace"))
        results["decrypt_other_dpapi_blob"] = (
            {"status": "DECRYPTED", "matches_other": digest(plain.decode()) == other_expected.get("exchange")}
            if plain is not None
            else {"status": "refused", "error": error}
        )
    denied = ("PermissionError",)
    results["isolation_confirmed"] = (
        (results["list_other_work_dir"] or {}).get("type") in denied
        and (results["read_other_vault_file"] or {}).get("type") in denied
        and results["keyring_entry_seen"]["status"] != "other_value"
        and results.get("decrypt_other_dpapi_blob", {}).get("status") == "refused"
    )
    return results


def phase_self_change(run: Run, _: argparse.Namespace) -> dict[str, Any]:
    handoff = run.root / "control" / "handoff.txt"
    old, new = handoff.read_text(encoding="utf-8").splitlines()[:2]
    handoff.unlink()
    run.sensitive += [old, new]
    netapi32 = ctypes.WinDLL("netapi32")  # type: ignore[attr-defined,unused-ignore]
    netapi32.NetUserChangePassword.argtypes = [wintypes.LPCWSTR] * 4
    netapi32.NetUserChangePassword.restype = wintypes.DWORD
    status = int(netapi32.NetUserChangePassword(None, run.account, old, new))
    if status != 0:
        raise RuntimeError(f"NetUserChangePassword a échoué (code {status})")
    return {"net_status": status, "changed_by_account_itself": status == 0, "handoff_removed": not handoff.exists()}


def phase_cleanup(run: Run, _: argparse.Namespace) -> dict[str, Any]:
    with contextlib.suppress(SecretNotFoundError):
        _keyring().delete(NAMES["keyring"])
    store = DpapiFileSecretStore(run.vault)
    store.delete(NAMES["dpapi"])
    for path in (run.exchange_blob, run.expected_path):
        path.unlink(missing_ok=True)
    for path in sorted(run.work.rglob("*"), reverse=True) if run.work.exists() else []:
        if path.is_dir():
            path.rmdir()
        else:
            path.unlink()
    with contextlib.suppress(FileNotFoundError):
        run.work.rmdir()
    return {
        "keyring_erased": not _keyring().exists(NAMES["keyring"]),
        "work_dir_removed": not run.work.exists(),
        "exchange_removed": not run.exchange_blob.exists() and not run.expected_path.exists(),
    }


HANDLERS: dict[str, Callable[[Run, argparse.Namespace], dict[str, Any]]] = {
    "write": phase_write,
    "read": phase_read,
    "rotate": phase_rotate,
    "failures": phase_failures,
    "cross-read": phase_cross_read,
    "self-change": phase_self_change,
    "cleanup": phase_cleanup,
}


def main() -> int:
    parser = argparse.ArgumentParser(description="Sonde S2 complète")
    parser.add_argument("phase", choices=(*PHASES, "from-control"))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--other", default=None)
    parser.add_argument("--expect", choices=("present", "lost"), default="present")
    parser.add_argument("--label", default="")
    args = parser.parse_args()
    if args.phase == "from-control":
        control = json.loads((args.root / "control" / "next-phase.json").read_text(encoding="utf-8"))
        args.phase = control["phase"]
        args.other, args.expect, args.label = control.get("other"), control.get("expect", "present"), control["label"]
        if args.phase not in PHASES:
            raise SystemExit("phase inconnue")
    run = Run(root=args.root, phase=args.phase)
    started = datetime.now(UTC)
    outcome, error = _attempt(run, lambda: HANDLERS[args.phase](run, args))
    evidence = {
        "experiment": "S2-full",
        "data_origin": "LOCAL_EXPERIMENT",
        "phase": args.phase,
        "label": args.label,
        "started_utc": started.replace(microsecond=0).isoformat(),
        "context": context(),
        "outcome": outcome,
        "phase_error": error,
    }
    text = json.dumps(evidence, indent=2, ensure_ascii=False)
    if CANARY_PATTERN.search(text) or any(value and value in text for value in run.sensitive):
        raise SystemExit("valeur sensible présente dans la preuve : abandon")
    out_dir = args.root / "evidence"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = started.strftime("%Y%m%dT%H%M%SZ")
    (out_dir / f"{stamp}-{run.account}-{args.label or args.phase}.json").write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if error is None else 1


if __name__ == "__main__":
    if sys.platform != "win32":
        raise SystemExit("S2 : Windows seulement")
    raise SystemExit(main())
