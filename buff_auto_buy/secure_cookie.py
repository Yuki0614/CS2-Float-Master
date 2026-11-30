"""使用 Windows DPAPI 加密本机当前用户的 BUFF Cookie。"""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes


class CookieProtectionError(RuntimeError):
    """Cookie 无法按当前 Windows 用户加解密。"""


if os.name == "nt":
    class DataBlob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(DataBlob), ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DataBlob),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(DataBlob), ctypes.POINTER(ctypes.c_wchar_p), ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DataBlob),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p


def _blob(value: bytes) -> tuple["DataBlob", ctypes.Array[ctypes.c_char]]:
    buffer = ctypes.create_string_buffer(value)
    return DataBlob(len(value), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte))), buffer


def protect(cookie: str) -> bytes:
    """用 Windows 当前用户密钥加密，数据库中仅保存返回的二进制密文。"""

    if os.name != "nt":
        raise CookieProtectionError("此版本只允许在 Windows 上保存 Cookie。")
    if not cookie.strip():
        raise CookieProtectionError("Cookie 不能为空。")
    source, source_buffer = _blob(cookie.encode("utf-8"))
    _ = source_buffer  # 必须让缓冲区在 CryptProtectData 返回前存活。
    encrypted = DataBlob()
    if not crypt32.CryptProtectData(ctypes.byref(source), "BUFF Auto Buy Cookie", None, None, None, 0, ctypes.byref(encrypted)):
        raise CookieProtectionError(ctypes.FormatError(ctypes.get_last_error()))
    try:
        return ctypes.string_at(encrypted.pbData, encrypted.cbData)
    finally:
        kernel32.LocalFree(encrypted.pbData)


def unprotect(ciphertext: bytes) -> str:
    """仅在向 buff.163.com 发请求前短暂解密到内存。"""

    if os.name != "nt":
        raise CookieProtectionError("此版本只允许在 Windows 上读取 Cookie。")
    source, source_buffer = _blob(ciphertext)
    _ = source_buffer
    plaintext = DataBlob()
    description = ctypes.c_wchar_p()
    if not crypt32.CryptUnprotectData(ctypes.byref(source), ctypes.byref(description), None, None, None, 0, ctypes.byref(plaintext)):
        raise CookieProtectionError(ctypes.FormatError(ctypes.get_last_error()))
    try:
        return ctypes.string_at(plaintext.pbData, plaintext.cbData).decode("utf-8")
    finally:
        if description:
            kernel32.LocalFree(description)
        kernel32.LocalFree(plaintext.pbData)
