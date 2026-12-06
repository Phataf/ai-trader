"""Droits d'utilisateur (stratégie locale) détenus par un compte : lecture, et retrait au nettoyage de S2.

Usage, dans une console élevée : ``python -I s2_lsa_rights.py list COMPTE`` puis, au nettoyage seulement,
``python -I s2_lsa_rights.py remove-all COMPTE``. Le Planificateur de tâches accorde ``SeBatchLogonRight`` au compte
d'une tâche enregistrée avec mot de passe ; ce droit survit à la suppression du compte (SID orphelin), d'où son
retrait explicite avant la suppression. Ne touche à aucun autre compte : refuse un compte administrateur.
"""

from __future__ import annotations

import ctypes
import json
import sys
from ctypes import wintypes
from typing import Any

_POLICY_LOOKUP_NAMES = 0x00000800
_POLICY_CREATE_ACCOUNT = 0x00000010
_STATUS_OBJECT_NAME_NOT_FOUND = 0xC0000034
_ADMIN_SIDS = ("S-1-5-32-544",)


class _LsaUnicodeString(ctypes.Structure):
    _fields_ = (("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT), ("Buffer", wintypes.LPWSTR))


class _LsaObjectAttributes(ctypes.Structure):
    _fields_ = (
        ("Length", wintypes.ULONG),
        ("RootDirectory", wintypes.HANDLE),
        ("ObjectName", ctypes.c_void_p),
        ("Attributes", wintypes.ULONG),
        ("SecurityDescriptor", ctypes.c_void_p),
        ("SecurityQualityOfService", ctypes.c_void_p),
    )


def _advapi() -> Any:
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined,unused-ignore]
    void_p, handle, ulong = ctypes.c_void_p, wintypes.HANDLE, wintypes.ULONG
    signatures: dict[str, tuple[list[Any], Any]] = {
        "LookupAccountNameW": (
            [wintypes.LPCWSTR, wintypes.LPCWSTR, void_p, void_p, void_p, void_p, void_p],
            wintypes.BOOL,
        ),
        "ConvertSidToStringSidW": ([void_p, ctypes.POINTER(void_p)], wintypes.BOOL),
        "LsaOpenPolicy": ([void_p, void_p, ulong, ctypes.POINTER(handle)], ulong),
        "LsaEnumerateAccountRights": ([handle, void_p, void_p, ctypes.POINTER(ulong)], ulong),
        "LsaRemoveAccountRights": ([handle, void_p, wintypes.BOOLEAN, void_p, ulong], ulong),
        "LsaFreeMemory": ([void_p], ulong),
        "LsaClose": ([handle], ulong),
    }
    for name, (argtypes, restype) in signatures.items():
        function = getattr(advapi32, name)
        function.argtypes, function.restype = argtypes, restype
    return advapi32


def _local_free(pointer: ctypes.c_void_p) -> None:
    kernel32 = ctypes.WinDLL("kernel32")  # type: ignore[attr-defined,unused-ignore]
    kernel32.LocalFree.argtypes, kernel32.LocalFree.restype = [ctypes.c_void_p], ctypes.c_void_p
    kernel32.LocalFree(pointer)


def _sid_of(account: str) -> tuple[ctypes.Array[ctypes.c_char], str]:
    advapi32 = _advapi()
    sid_size, domain_size, use = wintypes.DWORD(0), wintypes.DWORD(0), wintypes.DWORD()
    advapi32.LookupAccountNameW(
        None, account, None, ctypes.byref(sid_size), None, ctypes.byref(domain_size), ctypes.byref(use)
    )
    sid = ctypes.create_string_buffer(sid_size.value)
    domain = ctypes.create_unicode_buffer(domain_size.value)
    if not advapi32.LookupAccountNameW(
        None, account, sid, ctypes.byref(sid_size), domain, ctypes.byref(domain_size), ctypes.byref(use)
    ):
        raise SystemExit(f"compte introuvable : {account}")
    text = ctypes.c_void_p()
    if not advapi32.ConvertSidToStringSidW(sid, ctypes.byref(text)):
        raise SystemExit("SID illisible")
    value = ctypes.wstring_at(text.value) if text.value else ""
    _local_free(text)
    return sid, value


def _policy(access: int) -> wintypes.HANDLE:
    handle = wintypes.HANDLE()
    attributes = _LsaObjectAttributes()
    attributes.Length = ctypes.sizeof(attributes)
    status = _advapi().LsaOpenPolicy(None, ctypes.byref(attributes), access, ctypes.byref(handle))
    if status:
        raise SystemExit(f"LsaOpenPolicy a échoué (NTSTATUS {status:#x}) : console élevée requise")
    return handle


def list_rights(sid: ctypes.Array[ctypes.c_char]) -> list[str]:
    advapi32 = _advapi()
    handle = _policy(_POLICY_LOOKUP_NAMES)
    rights = ctypes.POINTER(_LsaUnicodeString)()
    count = wintypes.ULONG()
    try:
        status = advapi32.LsaEnumerateAccountRights(handle, sid, ctypes.byref(rights), ctypes.byref(count))
        if status == _STATUS_OBJECT_NAME_NOT_FOUND:
            return []
        if status:
            raise SystemExit(f"LsaEnumerateAccountRights a échoué (NTSTATUS {status:#x})")
        names = [rights[i].Buffer[: rights[i].Length // 2] for i in range(count.value)]
        advapi32.LsaFreeMemory(rights)
        return sorted(names)
    finally:
        advapi32.LsaClose(handle)


def remove_all(sid: ctypes.Array[ctypes.c_char]) -> None:
    advapi32 = _advapi()
    handle = _policy(_POLICY_LOOKUP_NAMES | _POLICY_CREATE_ACCOUNT)
    try:
        status = advapi32.LsaRemoveAccountRights(handle, sid, True, None, 0)
        if status and status != _STATUS_OBJECT_NAME_NOT_FOUND:
            raise SystemExit(f"LsaRemoveAccountRights a échoué (NTSTATUS {status:#x})")
    finally:
        advapi32.LsaClose(handle)


def main() -> int:
    if sys.platform != "win32" or len(sys.argv) != 3 or sys.argv[1] not in ("list", "remove-all"):
        raise SystemExit("usage : s2_lsa_rights.py list|remove-all COMPTE (Windows)")
    command, account = sys.argv[1], sys.argv[2]
    sid, sid_text = _sid_of(account)
    if sid_text in _ADMIN_SIDS or sid_text.endswith("-500") or not sid_text.startswith("S-1-5-21-"):
        raise SystemExit("refus : compte intégré ou groupe, seul le compte temporaire de S2 est visé")
    before = list_rights(sid)
    if command == "remove-all":
        remove_all(sid)
    print(json.dumps({"account": account, "rights_before": before, "rights_after": list_rights(sid)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
