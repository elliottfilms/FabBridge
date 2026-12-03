"""Secret storage. Windows: Windows Credential Manager (advapi32 CredWrite/CredRead/CredDelete via ctypes).

Secrets are never written to FabBridge's settings, database, logs or any file. Where no OS store is available
(non-Windows build) the fallback keeps them in memory for the running session only, and says so.
"""
from __future__ import annotations

import sys


class CredentialError(Exception):
    pass


class MemoryStore:
    """Session-only. Nothing is persisted."""
    persistent = False
    name = "memory (this session only)"

    def __init__(self):
        self._d: dict[str, str] = {}

    def get(self, target: str) -> str | None:
        return self._d.get(target)

    def set(self, target: str, secret: str) -> None:
        self._d[target] = secret

    def delete(self, target: str) -> None:
        self._d.pop(target, None)


class WindowsCredentialStore:
    persistent = True
    name = "Windows Credential Manager"
    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_LOCAL_MACHINE = 2

    def __init__(self, user: str = "FabBridge"):
        import ctypes
        from ctypes import wintypes
        self._ct, self.user = ctypes, user

        class FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

        class CREDENTIAL(ctypes.Structure):
            _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
                        ("Comment", wintypes.LPWSTR), ("LastWritten", FILETIME), ("CredentialBlobSize", wintypes.DWORD),
                        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)), ("Persist", wintypes.DWORD),
                        ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
                        ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR)]
        self._CRED = CREDENTIAL
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        adv.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIAL), wintypes.DWORD]
        adv.CredWriteW.restype = wintypes.BOOL
        adv.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(CREDENTIAL))]
        adv.CredReadW.restype = wintypes.BOOL
        adv.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        adv.CredDeleteW.restype = wintypes.BOOL
        adv.CredFree.argtypes = [ctypes.c_void_p]
        self._adv = adv

    def set(self, target: str, secret: str) -> None:
        ct = self._ct
        blob = secret.encode("utf-16-le")
        if len(blob) > 2560:                       # CRED_MAX_CREDENTIAL_BLOB_SIZE is 5*512 bytes
            raise CredentialError("secret too large for Windows Credential Manager")
        buf = (ct.c_ubyte * len(blob)).from_buffer_copy(blob)
        cred = self._CRED(Type=self.CRED_TYPE_GENERIC, TargetName=target, CredentialBlobSize=len(blob),
                          CredentialBlob=ct.cast(buf, ct.POINTER(ct.c_ubyte)), Persist=self.CRED_PERSIST_LOCAL_MACHINE,
                          UserName=self.user)
        if not self._adv.CredWriteW(ct.byref(cred), 0):
            raise CredentialError(f"Credential Manager refused the write (error {ct.get_last_error()})")

    def get(self, target: str) -> str | None:
        ct = self._ct
        p = ct.POINTER(self._CRED)()
        if not self._adv.CredReadW(target, self.CRED_TYPE_GENERIC, 0, ct.byref(p)):
            return None                            # not found (error 1168) or unreadable: treated as "no secret"
        try:
            c = p.contents
            raw = ct.string_at(c.CredentialBlob, c.CredentialBlobSize)
            return raw.decode("utf-16-le")
        finally:
            self._adv.CredFree(p)

    def delete(self, target: str) -> None:
        self._adv.CredDeleteW(target, self.CRED_TYPE_GENERIC, 0)


def default_store():
    if sys.platform == "win32":
        try:
            return WindowsCredentialStore()
        except Exception:                           # extremely unlikely; never crash the app over this
            pass
    return MemoryStore()
