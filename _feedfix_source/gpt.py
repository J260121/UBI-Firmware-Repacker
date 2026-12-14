"""Minimal GPT (GUID Partition Table) reader for eMMC raw images."""
from __future__ import annotations

import struct
from dataclasses import dataclass


@dataclass
class GptPartition:
    index: int
    name: str
    type_guid: str
    start_lba: int
    end_lba: int
    size: int
    offset: int = 0


def _guid(raw: bytes) -> str:
    if len(raw) != 16:
        return ""
    d1, d2, d3 = struct.unpack_from("<IHH", raw, 0)
    tail = raw[8:].hex().upper()
    return f"{d1:08X}-{d2:04X}-{d3:04X}-{tail[:4]}-{tail[4:]}"


def parse_gpt(data: bytes) -> list[GptPartition] | None:
    """在 512/4096 字节扇区两种布局下解析 GPT；失败返回 None。"""
    for sector in (512, 4096):
        off = sector
        if data[off:off + 8] != b"EFI PART":
            continue
        header_size = struct.unpack_from("<I", data, off + 12)[0]
        if header_size < 92:
            continue
        entries_lba, count, entry_size = struct.unpack_from("<QII", data, off + 72)
        if entry_size < 128 or not 1 <= count <= 256:
            continue
        entries_off = entries_lba * sector
        parts: list[GptPartition] = []
        for index in range(count):
            entry = data[entries_off + index * entry_size:
                         entries_off + index * entry_size + 128]
            if len(entry) < 128:
                break
            if entry[:16] == b"\0" * 16:
                continue
            start, end = struct.unpack_from("<QQ", entry, 32)
            name = entry[56:128].decode("utf-16le", "replace").rstrip("\0")
            parts.append(GptPartition(index + 1, name, _guid(entry[:16]),
                                      start, end, (end - start + 1) * sector,
                                      start * sector))
        return parts or None
    return None
