"""
Tiny wrapper around Windows Credential Manager (generic credentials), standard library only.
Windows encrypts these with your user account (DPAPI); you can see them in
Control Panel → Credential Manager → Windows Credentials.
"""

import ctypes
import ctypes.wintypes as wt
import sys

TARGET = "DeskPulse:gmail"
OLD_TARGETS = ("UnreadWallpaper:gmail",)  # names used by earlier versions
CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
ERROR_NOT_FOUND = 1168


class CREDENTIAL(ctypes.Structure):
    _fields_ = [
        ("Flags", wt.DWORD),
        ("Type", wt.DWORD),
        ("TargetName", wt.LPWSTR),
        ("Comment", wt.LPWSTR),
        ("LastWritten", wt.FILETIME),
        ("CredentialBlobSize", wt.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", wt.DWORD),
        ("AttributeCount", wt.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wt.LPWSTR),
        ("UserName", wt.LPWSTR),
    ]


if sys.platform == "win32":
    _adv = ctypes.WinDLL("advapi32", use_last_error=True)
    _adv.CredReadW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.POINTER(ctypes.POINTER(CREDENTIAL))]
    _adv.CredReadW.restype = wt.BOOL
    _adv.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIAL), wt.DWORD]
    _adv.CredWriteW.restype = wt.BOOL
    _adv.CredDeleteW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD]
    _adv.CredDeleteW.restype = wt.BOOL
    _adv.CredFree.argtypes = [ctypes.c_void_p]
else:  # lets the server be imported (e.g. by the tests) on other systems; nothing is stored there
    _adv = None


def save(username, secret, target=TARGET, comment="Gmail app password for DeskPulse"):
    if _adv is None:
        raise OSError("Windows Credential Manager is only available on Windows")
    blob = secret.encode("utf-16-le")
    buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
    c = CREDENTIAL()
    c.Type = CRED_TYPE_GENERIC
    c.TargetName = target
    c.Comment = comment
    c.CredentialBlobSize = len(blob)
    c.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))
    c.Persist = CRED_PERSIST_LOCAL_MACHINE
    c.UserName = username or ""
    if not _adv.CredWriteW(ctypes.byref(c), 0):
        raise ctypes.WinError(ctypes.get_last_error())


def load(target=TARGET):
    """Return (username, secret) or (None, None) if not stored."""
    user, secret = _load(target)
    if secret is None and target == TARGET:
        for old in OLD_TARGETS:  # carry over a password saved by an earlier version
            user, secret = _load(old)
            if secret is not None:
                save(user, secret)
                delete(old)
                break
    return user, secret


def _load(target):
    if _adv is None:
        return None, None
    p = ctypes.POINTER(CREDENTIAL)()
    if not _adv.CredReadW(target, CRED_TYPE_GENERIC, 0, ctypes.byref(p)):
        err = ctypes.get_last_error()
        if err == ERROR_NOT_FOUND:
            return None, None
        raise ctypes.WinError(err)
    try:
        c = p.contents
        secret = ctypes.string_at(c.CredentialBlob, c.CredentialBlobSize).decode("utf-16-le")
        return c.UserName, secret
    finally:
        _adv.CredFree(p)


def delete(target=TARGET):
    if _adv is None:
        return
    if not _adv.CredDeleteW(target, CRED_TYPE_GENERIC, 0):
        err = ctypes.get_last_error()
        if err != ERROR_NOT_FOUND:
            raise ctypes.WinError(err)
