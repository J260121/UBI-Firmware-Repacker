"""Rebuild a raw UBI partition image with a new rootfs volume.

Supports the Q3000 two-volume layout (kernel + rootfs).  The output is a full
UBI partition image (all PEBs, free PEBs erased), so it can be written back to
the NAND UBI partition with a programmer or vendor flashing tool.
"""
from __future__ import annotations

import math
import struct
from pathlib import Path

from device_tree import Fit, fdt, value
from ubi import FF, UbiImage, crc, require


def partition_pebs(image) -> int:
    """Find the UBI partition size (in PEBs) from the kernel device tree."""
    ubi = image.ubi
    peb = ubi.geometry.peb
    try:
        _, nodes = fdt(Fit.parse(image.kernel).dtb)
        for node in nodes.values():
            if value(node, "label") != "ubi":
                continue
            reg = node.get("reg", b"")
            size = 0
            if len(reg) == 8:
                size = int.from_bytes(reg[4:8], "big")
            elif len(reg) >= 16:
                size = int.from_bytes(reg[-8:], "big")
            if size and size % peb == 0 and size // peb >= ubi.block_count:
                return size // peb
    except Exception:
        pass
    return max((len(ubi.raw) + peb - 1) // peb,
               sum(v.reserved for v in ubi.volumes.values()) + 2)


def write_ubi(image, root: bytes, destination: Path, report=None) -> int:
    require(image.ubi is not None, "不是 UBI 镜像。")
    ubi = image.ubi
    g = ubi.geometry
    peb, leb = g.peb, g.leb
    pebs = partition_pebs(image)
    raw = bytearray(bytes(ubi.raw))
    if len(raw) < pebs * peb:
        raw += FF * (pebs * peb - len(raw))
    else:
        raw = raw[:pebs * peb]

    vol = ubi.volumes["rootfs"]
    entries = dict(vol.entries)
    need = (len(root) + leb - 1) // leb
    require(need <= vol.reserved,
            f"新 rootfs 需要 {need} 个 LEB，超过 rootfs 卷预留的 {vol.reserved} 个。")

    template_off = entries[min(entries)].offset
    template_ec = bytes(raw[template_off:template_off + 64])
    template_vid = bytearray(raw[template_off + g.vid:template_off + g.vid + 64])

    def vid_header(lnum: int) -> bytes:
        h = bytearray(template_vid)
        struct.pack_into(">I", h, 8, 1)        # vol_id
        struct.pack_into(">I", h, 12, lnum)   # lnum
        for at in (16, 20, 24, 28, 32):
            struct.pack_into(">I", h, at, 0)  # data_size/used/pad/crc
        struct.pack_into(">I", h, 60, crc(bytes(h[:60])))
        return bytes(h)

    used = set()
    for volume in ubi.volumes.values():
        used.update(m.offset for m in volume.entries.values())
    used.update((0, peb))  # layout-volume PEBs
    free = [i * peb for i in range(2, pebs) if i * peb not in used]

    for lnum in range(need):
        if lnum in entries:
            off = entries[lnum].offset
        else:
            require(free, "UBI 空闲 PEB 不足，无法扩展 rootfs。")
            off = free.pop(0)
            raw[off:off + 64] = template_ec
        chunk = root[lnum * leb:(lnum + 1) * leb]
        chunk += b"\0" * (leb - len(chunk))
        raw[off + g.vid:off + g.vid + 64] = vid_header(lnum)
        raw[off + g.data:off + g.data + leb] = chunk

    for lnum in sorted(set(entries) - set(range(need))):
        off = entries[lnum].offset
        raw[off + g.vid:off + g.vid + 64] = FF * 64
        raw[off + g.data:off + g.data + leb] = FF * leb

    destination.write_bytes(raw)
    if report:
        report(f"UBI 重打包：{need} 个 rootfs LEB，输出 {pebs} 个 PEB（{pebs * peb // 1024 // 1024} MiB）。")
    return need
