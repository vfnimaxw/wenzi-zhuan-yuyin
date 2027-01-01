"""Small Windows DPAPI wrapper so the API token is not stored in plaintext."""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes


class SecureStoreError(RuntimeError):
    pass


class DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


_crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_crypt32.CryptProtectData.argtypes = [
    ctypes.POINTER(DATA_BLOB),
    wintypes.LPCWSTR,
    ctypes.POINTER(DATA_BLOB),
    ctypes.c_void_p,
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(DATA_BLOB),
]
_crypt32.CryptProtectData.restype = wintypes.BOOL
_crypt32.CryptUnprotectData.argtypes = [
    ctypes.POINTER(DATA_BLOB),
    ctypes.POINTER(wintypes.LPWSTR),
    ctypes.POINTER(DATA_BLOB),
    ctypes.c_void_p,
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(DATA_BLOB),
]
_crypt32.CryptUnprotectData.restype = wintypes.BOOL
_kernel32.LocalFree.argtypes = [ctypes.c_void_p]
_kernel32.LocalFree.restype = ctypes.c_void_p

_CRYPTPROTECT_UI_FORBIDDEN = 0x1
_ENTROPY = b"TTSvrhr/access-token/v1"


def _make_blob(data: bytes) -> tuple[DATA_BLOB, object]:
    if not data:
        return DATA_BLOB(0, None), None
    buffer = ctypes.create_string_buffer(data, len(data))
    return DATA_BLOB(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte))), buffer


def _take_blob(blob: DATA_BLOB) -> bytes:
    try:
        return ctypes.string_at(blob.pbData, blob.cbData)
    finally:
        if blob.pbData:
            _kernel32.LocalFree(blob.pbData)


def protect_text(text: str) -> str:
    """Encrypt text for the current Windows user and return base64."""

    if not text:
        return ""
    source_bytes = text.encode("utf-8")
    source, _source_buffer = _make_blob(source_bytes)
    entropy, _entropy_buffer = _make_blob(_ENTROPY)
    output = DATA_BLOB()
    ok = _crypt32.CryptProtectData(
        ctypes.byref(source),
        "TTS Player access token",
        ctypes.byref(entropy),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(output),
    )
    if not ok:
        raise SecureStoreError(f"Windows DPAPI 加密失败（错误 {ctypes.get_last_error()}）。")
    try:
        return base64.b64encode(_take_blob(output)).decode("ascii")
    finally:
        output = DATA_BLOB()


def unprotect_text(encoded: str) -> str:
    """Decrypt a value produced by :func:`protect_text` for this Windows user."""

    if not encoded:
        return ""
    try:
        cipher = base64.b64decode(encoded, validate=True)
    except Exception as exc:
        raise SecureStoreError("本机保存的 Access Token 格式无效。") from exc
    source, _source_buffer = _make_blob(cipher)
    entropy, _entropy_buffer = _make_blob(_ENTROPY)
    output = DATA_BLOB()
    ok = _crypt32.CryptUnprotectData(
        ctypes.byref(source),
        None,
        ctypes.byref(entropy),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(output),
    )
    if not ok:
        raise SecureStoreError(
            f"无法解密本机保存的 Access Token（Windows 错误 {ctypes.get_last_error()}）。"
        )
    try:
        raw = _take_blob(output)
    finally:
        output = DATA_BLOB()
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SecureStoreError("本机保存的 Access Token 解码失败。") from exc
