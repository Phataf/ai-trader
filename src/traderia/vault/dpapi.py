"""DPAPI Windows en portée utilisateur, par ``ctypes`` (aucune dépendance supplémentaire, ADR 0007).

Les données chiffrées ne se déchiffrent que sous le même compte Windows, sur la même machine.
``CRYPTPROTECT_UI_FORBIDDEN`` interdit toute fenêtre : un service sans session interactive échoue au lieu
d'attendre. Un sel applicatif (« entropie ») lie les blocs au coffre de traderia.
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from typing import Final

ENTROPY: Final = b"traderia.vault.v1"
_CRYPTPROTECT_UI_FORBIDDEN: Final = 0x1


class DpapiUnavailableError(RuntimeError):
    """DPAPI absent (système autre que Windows) ou appel refusé."""


class _Blob(ctypes.Structure):
    _fields_ = (("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char)))


def _blob(data: bytes) -> tuple[_Blob, ctypes.Array[ctypes.c_char]]:
    buffer = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))), buffer


def _call(function_name: str, data: bytes, entropy: bytes) -> bytes:
    if sys.platform != "win32":
        raise DpapiUnavailableError("DPAPI n'existe que sous Windows")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)  # type: ignore[attr-defined,unused-ignore]
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined,unused-ignore]
    data_in, _keep_in = _blob(data)
    entropy_in, _keep_entropy = _blob(entropy)
    out = _Blob()
    function = getattr(crypt32, function_name)
    ok = function(
        ctypes.byref(data_in), None, ctypes.byref(entropy_in), None, None, _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out)
    )
    if not ok:
        code = ctypes.get_last_error()  # type: ignore[attr-defined,unused-ignore]
        raise DpapiUnavailableError(f"{function_name} a échoué (code Windows {code})")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


def protect(data: bytes, entropy: bytes = ENTROPY) -> bytes:
    return _call("CryptProtectData", data, entropy)


def unprotect(blob: bytes, entropy: bytes = ENTROPY) -> bytes:
    return _call("CryptUnprotectData", blob, entropy)
