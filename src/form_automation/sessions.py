"""Per-process exclusive account lease; optional Windows DPAPI cookie vault."""
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path


class AccountBusy(RuntimeError):
    pass


class AccountLease:
    def __init__(self, root: Path, alias: str):
        self.path = root / "accounts" / f"{alias}.lock"
        self.handle = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = self.path.open("a+b", buffering=0)
        try:
            if os.fstat(self.handle.fileno()).st_size == 0:
                self.handle.write(b"0")
            self.handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.handle.close()
            self.handle = None
            raise AccountBusy("Account is already leased by another task") from exc
        return self

    def __exit__(self, *_):
        if self.handle:
            if os.name == "nt":
                import msvcrt
                self.handle.seek(0)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle, fcntl.LOCK_UN)
            self.handle.close()


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]


def _dpapi(data: bytes, protect: bool) -> bytes:
    if os.name != "nt":
        raise RuntimeError("DPAPI sessions require Windows")
    buffer = ctypes.create_string_buffer(data)
    incoming = _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    outgoing = _Blob()
    dll = ctypes.WinDLL("crypt32", use_last_error=True)
    if protect:
        ok = dll.CryptProtectData(ctypes.byref(incoming), None, None, None, None, 1, ctypes.byref(outgoing))
    else:
        ok = dll.CryptUnprotectData(ctypes.byref(incoming), None, None, None, None, 1, ctypes.byref(outgoing))
    if not ok:
        raise OSError("DPAPI operation failed")
    try:
        return ctypes.string_at(outgoing.data, outgoing.size)
    finally:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.LocalFree.argtypes = [ctypes.c_void_p]
        kernel.LocalFree(ctypes.cast(outgoing.data, ctypes.c_void_p))


class CookieVault:
    def __init__(self, root: Path, alias: str, platform: str):
        self.path = root / "sessions" / f"{alias}-{platform}.dpapi"

    def load(self) -> list[dict]:
        if not self.path.exists():
            return []
        return json.loads(_dpapi(self.path.read_bytes(), False))

    def save(self, cookies: list[dict]):
        encrypted = _dpapi(json.dumps(cookies).encode(), True)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".new")
        temporary.write_bytes(encrypted)
        temporary.replace(self.path)


def expiry_summary(cookies, due):
    if not cookies:
        return "无已保存会话，启动时检查登录"
    expiry = [float(c.get("expires") or -1) for c in cookies]
    early = sum(0 < t <= due.timestamp() for t in expiry)
    return f"到点前过期 {early} 项，无固定期限 {sum(t <= 0 for t in expiry)} 项，登录以页面为准"
