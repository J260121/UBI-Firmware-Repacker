"""Minimal LZO decompressor backed by liblzo2 (ctypes).

只实现 ubireader / PySquashfsImage 需要的解压接口，避免额外 Python 依赖。
"""

from __future__ import annotations

import ctypes
import os
from pathlib import Path
from typing import Optional

_DLL = None


def _find_dll() -> Path:
    here = Path(__file__).resolve().parent
    candidates = [
        here / "liblzo2-2.dll",
        here / "sqfs-tools" / "liblzo2-2.dll",
        here.parent / "sqfs-tools" / "liblzo2-2.dll",
        Path(getattr(__import__("sys"), "_MEIPASS", "")) / "sqfs-tools" / "liblzo2-2.dll",
        Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32" / "liblzo2-2.dll",
    ]
    for p in candidates:
        if p.is_file():
            return p
    raise OSError("找不到 liblzo2-2.dll（LZO 解压需要）")


def _dll():
    global _DLL
    if _DLL is None:
        dll = ctypes.CDLL(str(_find_dll()))
        fn = dll.lzo1x_decompress_safe
        fn.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p,
                       ctypes.POINTER(ctypes.c_size_t), ctypes.c_void_p]
        fn.restype = ctypes.c_int
        _DLL = dll
    return _DLL


def decompress(data: bytes, output_size_hint: Optional[int] = None) -> bytes:
    if not data:
        return b""
    hint = int(output_size_hint or max(len(data) * 8, 64 * 1024))
    src = ctypes.create_string_buffer(bytes(data), len(data))
    dst = ctypes.create_string_buffer(hint)
    out_len = ctypes.c_size_t(hint)
    rc = _dll().lzo1x_decompress_safe(
        ctypes.cast(src, ctypes.c_void_p), len(data),
        ctypes.cast(dst, ctypes.c_void_p), ctypes.byref(out_len), None,
    )
    if rc != 0:
        raise ValueError(f"LZO 解压失败：{rc}")
    return dst.raw[: out_len.value]


class LZOCompressor:
    """ubireader 使用的接口。"""

    @staticmethod
    def decompress(data: bytes, output_size_hint: Optional[int] = None) -> bytes:
        return decompress(data, output_size_hint)
