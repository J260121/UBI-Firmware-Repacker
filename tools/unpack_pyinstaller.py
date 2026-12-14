#!/usr/bin/env python3
"""Minimal PyInstaller CArchive extractor (no external deps).

Usage: python unpack_pyinstaller.py <exe> <outdir>
"""
import os
import struct
import sys
import zlib

MAGIC = b"MEI\014\013\012\013\016"


def main() -> int:
    exe, outdir = sys.argv[1], sys.argv[2]
    data = open(exe, "rb").read()
    pos = data.rfind(MAGIC)
    if pos < 0:
        print("cookie not found")
        return 1
    cookie = struct.unpack("!8sIIII64s", data[pos:pos + 88])
    pkg_len, toc_off, toc_len, pyver, pylib = cookie[1:]
    print(f"cookie@{pos} pkg_len={pkg_len} toc_off={toc_off} toc_len={toc_len} pyver={pyver} pylib={pylib.rstrip(b'\\0')!r}")

    # Two known layouts: TOC right before cookie (>=2.1) or at cookie+88.
    candidates = [pos - toc_len, pos + 88, toc_off]
    toc_pos = None
    for c in candidates:
        if 0 <= c < len(data):
            n, = struct.unpack("!I", data[c:c + 4])
            if 0 < n < toc_len and toc_len % n == 0:
                toc_pos = c
                break
    if toc_pos is None:
        print("cannot locate TOC")
        return 1
    print(f"toc_pos={toc_pos} first_entry_len={n}")

    os.makedirs(outdir, exist_ok=True)
    # pkg_len counts payload + TOC + 88-byte cookie, so payload starts at:
    pkg_start = pos + 88 - pkg_len
    print(f"pkg_start={pkg_start}")
    rows = []
    off_entry = 0
    while off_entry < toc_len:
        # entries are variable length, 16-byte aligned, no global stride
        e = data[toc_pos + off_entry: toc_pos + off_entry + 18]
        entry_len, off, clen, ulen, cflag, tc = struct.unpack("!IIIIBc", e)
        full = data[toc_pos + off_entry: toc_pos + off_entry + entry_len]
        name = full[18:].split(b"\0", 1)[0].decode("utf-8", "replace")
        off_entry += entry_len
        raw = data[pkg_start + off: pkg_start + off + clen]
        blob = zlib.decompress(raw) if cflag else raw
        tc = tc.decode("latin-1")
        rows.append((name, tc, cflag, clen, ulen))
        safe = name.replace("/", os.sep).replace("\\", "_")
        dest = os.path.join(outdir, safe)
        os.makedirs(os.path.dirname(dest) or outdir, exist_ok=True)
        try:
            with open(dest, "wb") as f:
                f.write(blob)
        except OSError as exc:
            print(f"skip {name}: {exc}")

    rows.sort(key=lambda r: r[0])
    for name, tc, cflag, clen, ulen in rows:
        print(f"{tc} {cflag} {clen:>9} {ulen:>9}  {name}")
    print(f"extracted {len(rows)} entries to {outdir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
