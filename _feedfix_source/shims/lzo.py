"""python-lzo 的极小替代：只实现 PySquashfsImage 需要的 decompress。"""

from __future__ import annotations

from lzallright import decompress as _decompress


def decompress(src: bytes, header: bool = False, outlen: int | None = None) -> bytes:
    return _decompress(src, outlen)
