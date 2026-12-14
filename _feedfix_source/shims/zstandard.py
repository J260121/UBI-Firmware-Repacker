"""Minimal zstandard decompressor backed by libzstd (ctypes)."""

from __future__ import annotations

import ctypes
from pathlib import Path

_DLL = None


def _find_dll() -> Path:
    here = Path(__file__).resolve().parent
    candidates = [
        here / "libzstd.dll",
        here / "sqfs-tools" / "libzstd.dll",
        here.parent / "sqfs-tools" / "libzstd.dll",
        Path(getattr(__import__("sys"), "_MEIPASS", "")) / "sqfs-tools" / "libzstd.dll",
    ]
    for p in candidates:
        if p.is_file():
            return p
    raise OSError("找不到 libzstd.dll（ZSTD 解压需要）")


def _dll():
    global _DLL
    if _DLL is None:
        dll = ctypes.CDLL(str(_find_dll()))
        dll.ZSTD_decompress.argtypes = [ctypes.c_void_p, ctypes.c_size_t,
                                        ctypes.c_void_p, ctypes.c_size_t]
        dll.ZSTD_decompress.restype = ctypes.c_size_t
        dll.ZSTD_isError.argtypes = [ctypes.c_size_t]
        dll.ZSTD_isError.restype = ctypes.c_uint
        _DLL = dll
    return _DLL


class ZstdDecompressor:
    def __init__(self, *args, **kwargs):
        pass

    def decompress(self, data: bytes, max_output_size: int = 0) -> bytes:
        src = ctypes.create_string_buffer(bytes(data), len(data))
        size = int(max_output_size or max(len(data) * 8, 64 * 1024))
        dst = ctypes.create_string_buffer(size)
        rc = _dll().ZSTD_decompress(ctypes.cast(dst, ctypes.c_void_p), size,
                                    ctypes.cast(src, ctypes.c_void_p), len(data))
        if _dll().ZSTD_isError(rc):
            raise ValueError("ZSTD 解压失败")
        return dst.raw[:rc]


def decompress(data: bytes, max_output_size: int = 0) -> bytes:
    """ubireader 使用的模块级接口。"""
    return ZstdDecompressor().decompress(data, max_output_size)
