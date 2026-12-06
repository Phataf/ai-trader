"""Droits NTFS réservés au compte courant, par l'API Windows (``ctypes``, sans commande externe ni dépendance).

Le répertoire du coffre et chaque fichier reçoivent une liste de contrôle d'accès **protégée** (aucun héritage) avec
une seule entrée : le SID du compte courant, contrôle total. Les droits sont relus après écriture : si la liste lue
n'est pas exactement celle-là, ``AclError`` est levée et le coffre refuse de servir (échec fermé). Hors Windows :
mode 0700 (répertoire) ou 0600 (fichier), vérifié de même.

Limite : un administrateur local peut prendre possession d'un fichier ; le chiffrement DPAPI par compte protège
alors le contenu.
"""

from __future__ import annotations

import ctypes
import os
import re
import stat
import sys
from ctypes import wintypes
from pathlib import Path
from typing import Any, Final

_TOKEN_QUERY: Final = 0x0008
_TOKEN_USER: Final = 1
_DACL_SECURITY_INFORMATION: Final = 0x00000004
_PROTECTED_DACL_SECURITY_INFORMATION: Final = 0x80000000
_SDDL_REVISION_1: Final = 1
_ACE = re.compile(r"\(([^)]*)\)")


class AclError(RuntimeError):
    """Droits du coffre impossibles à appliquer ou non conformes après relecture."""


def _dll(name: str) -> Any:
    return ctypes.WinDLL(name, use_last_error=True)  # type: ignore[attr-defined,unused-ignore]


def _api() -> tuple[Any, Any]:
    """advapi32 et kernel32 avec des signatures explicites (poignées et pointeurs 64 bits)."""
    advapi32, kernel32 = _dll("advapi32"), _dll("kernel32")
    handle, dword, void_p = wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p
    kernel32.GetCurrentProcess.argtypes, kernel32.GetCurrentProcess.restype = [], handle
    kernel32.CloseHandle.argtypes, kernel32.CloseHandle.restype = [handle], wintypes.BOOL
    kernel32.LocalFree.argtypes, kernel32.LocalFree.restype = [void_p], void_p
    signatures: dict[str, list[Any]] = {
        "OpenProcessToken": [handle, dword, ctypes.POINTER(handle)],
        "GetTokenInformation": [handle, ctypes.c_int, void_p, dword, ctypes.POINTER(dword)],
        "ConvertSidToStringSidW": [void_p, ctypes.POINTER(void_p)],
        "GetFileSecurityW": [wintypes.LPCWSTR, dword, void_p, dword, ctypes.POINTER(dword)],
        "ConvertSecurityDescriptorToStringSecurityDescriptorW": [
            void_p,
            dword,
            dword,
            ctypes.POINTER(void_p),
            ctypes.POINTER(dword),
        ],
        "ConvertStringSecurityDescriptorToSecurityDescriptorW": [
            wintypes.LPCWSTR,
            dword,
            ctypes.POINTER(void_p),
            ctypes.POINTER(dword),
        ],
        "SetFileSecurityW": [wintypes.LPCWSTR, dword, void_p],
    }
    for name, argtypes in signatures.items():
        function = getattr(advapi32, name)
        function.argtypes, function.restype = argtypes, wintypes.BOOL
    return advapi32, kernel32


def _take_wide(kernel32: Any, pointer: ctypes.c_void_p) -> str:
    try:
        return str(ctypes.wstring_at(pointer.value)) if pointer.value else ""
    finally:
        kernel32.LocalFree(pointer)


def _fail(what: str) -> AclError:
    code = ctypes.get_last_error()  # type: ignore[attr-defined,unused-ignore]
    return AclError(f"{what} (erreur Windows {code})")


def current_user_sid() -> str:
    """SID du compte courant, lu dans le jeton du processus."""
    if sys.platform != "win32":
        raise AclError("SID : Windows seulement")
    advapi32, kernel32 = _api()
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)):
        raise _fail("jeton du processus illisible")
    try:
        needed = wintypes.DWORD()
        advapi32.GetTokenInformation(token, _TOKEN_USER, None, 0, ctypes.byref(needed))
        buffer = ctypes.create_string_buffer(needed.value)
        if not advapi32.GetTokenInformation(token, _TOKEN_USER, buffer, needed, ctypes.byref(needed)):
            raise _fail("utilisateur du jeton illisible")
        sid_pointer = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
        text = ctypes.c_void_p()
        if not advapi32.ConvertSidToStringSidW(sid_pointer, ctypes.byref(text)):
            raise _fail("SID illisible")
        return _take_wide(kernel32, text)
    finally:
        kernel32.CloseHandle(token)


def dacl_sddl(path: Path) -> str:
    """Liste de contrôle d'accès de ``path`` en SDDL (``D:...``)."""
    if sys.platform != "win32":
        raise AclError("SDDL : Windows seulement")
    advapi32, kernel32 = _api()
    needed = wintypes.DWORD()
    advapi32.GetFileSecurityW(str(path), _DACL_SECURITY_INFORMATION, None, 0, ctypes.byref(needed))
    buffer = ctypes.create_string_buffer(needed.value)
    if not advapi32.GetFileSecurityW(str(path), _DACL_SECURITY_INFORMATION, buffer, needed, ctypes.byref(needed)):
        raise _fail(f"droits de {path.name} illisibles")
    text = ctypes.c_void_p()
    if not advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW(
        buffer, _SDDL_REVISION_1, _DACL_SECURITY_INFORMATION, ctypes.byref(text), None
    ):
        raise _fail("conversion SDDL impossible")
    return _take_wide(kernel32, text)


def _same_account(trustee: str, sid: str) -> bool:
    # SDDL écrit certains comptes sous un alias : « LA » est l'Administrateur intégré (RID 500).
    return trustee == sid or (trustee == "LA" and sid.endswith("-500"))


def is_reserved_to_current_user(path: Path) -> bool:
    if sys.platform != "win32":
        mode = stat.S_IMODE(path.stat().st_mode)
        return mode & 0o077 == 0 and path.stat().st_uid == os.getuid()
    sddl = dacl_sddl(path)
    if not sddl.startswith("D:P"):
        return False  # héritage actif
    aces = _ACE.findall(sddl)
    return len(aces) == 1 and aces[0].startswith("A;") and _same_account(aces[0].rsplit(";", 1)[-1], current_user_sid())


def restrict_to_current_user(path: Path) -> None:
    """Réserve ``path`` (répertoire ou fichier) au compte courant, puis vérifie par relecture."""
    if sys.platform != "win32":
        path.chmod(0o700 if path.is_dir() else 0o600)
    else:
        inherit = "OICI" if path.is_dir() else ""
        sddl = f"D:P(A;{inherit};FA;;;{current_user_sid()})"
        advapi32, kernel32 = _api()
        descriptor = ctypes.c_void_p()
        if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl, _SDDL_REVISION_1, ctypes.byref(descriptor), None
        ):
            raise _fail("descripteur de sécurité invalide")
        try:
            flags = _DACL_SECURITY_INFORMATION | _PROTECTED_DACL_SECURITY_INFORMATION
            if not advapi32.SetFileSecurityW(str(path), flags, descriptor):
                raise _fail(f"droits de {path.name} non appliqués")
        finally:
            kernel32.LocalFree(descriptor)
    if not is_reserved_to_current_user(path):
        raise AclError(f"droits de {path.name} non conformes après application : refus")
