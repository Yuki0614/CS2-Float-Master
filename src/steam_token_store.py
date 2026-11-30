"""使用 Windows DPAPI 为当前用户保存 Steam 刷新令牌。"""

from __future__ import annotations

import ctypes
import json
import os
from ctypes import wintypes
from pathlib import Path

from .app_config import PROJECT_DIR


TOKEN_PATH = PROJECT_DIR / "data" / "private" / "steam_gc_token.bin"


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def _crypt(data: bytes, *, protect: bool) -> bytes:
    if os.name != "nt":
        raise OSError("保存 Steam 登录状态需要 Windows DPAPI")
    source_buffer = ctypes.create_string_buffer(data)
    source = _DataBlob(len(data), ctypes.cast(source_buffer, ctypes.POINTER(ctypes.c_byte)))
    destination = _DataBlob()
    crypt32 = ctypes.windll.crypt32
    action = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    action.argtypes = [
        ctypes.POINTER(_DataBlob), ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DataBlob),
    ]
    action.restype = wintypes.BOOL
    if not action(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(destination)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(destination.pbData, destination.cbData)
    finally:
        local_free = ctypes.windll.kernel32.LocalFree
        local_free.argtypes = [ctypes.c_void_p]
        local_free.restype = ctypes.c_void_p
        local_free(ctypes.cast(destination.pbData, ctypes.c_void_p))


def save_token(token: str, path: Path = TOKEN_PATH) -> None:
    encrypted = _crypt(token.encode("utf-8"), protect=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_bytes(encrypted)
    temporary.replace(path)


def load_token(path: Path = TOKEN_PATH) -> str | None:
    try:
        encrypted = path.read_bytes()
    except FileNotFoundError:
        return None
    return _crypt(encrypted, protect=False).decode("utf-8")


def forget_token(path: Path = TOKEN_PATH) -> None:
    path.unlink(missing_ok=True)


def load_vault(path: Path = TOKEN_PATH) -> dict:
    """读取多账号库；旧版单令牌文件会在下次写入时迁移。"""
    raw = load_token(path)
    if raw is None:
        return {"version": 2, "selected": "", "accounts": {}}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        value = None
    if isinstance(value, dict) and value.get("version") == 2 and isinstance(value.get("accounts"), dict):
        return value
    if raw:
        return {
            "version": 2,
            "selected": "__legacy__",
            "accounts": {"__legacy__": {"label": "此前保存的账号", "steam_id": "", "refresh_token": raw}},
        }
    return {"version": 2, "selected": "", "accounts": {}}


def save_vault(vault: dict, path: Path = TOKEN_PATH) -> None:
    if not vault.get("accounts"):
        forget_token(path)
        return
    save_token(json.dumps(vault, ensure_ascii=False, separators=(",", ":")), path)
