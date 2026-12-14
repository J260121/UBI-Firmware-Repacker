#!/usr/bin/env python3
"""PyInstaller CArchive extractor for newer layouts (Python 3.12 / PyInstaller 6)."""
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
    _magic, pkg_len, toc_off, toc_len, pyver, pylib = struct.unpack("!8sIIII64s", data[pos:pos + 88])
    pkg_start = pos + 88 - pkg_len
    toc_pos = pkg_start + toc_off
    print(f"cookie@{pos} pkg_len={pkg_len} toc_off={toc_off} toc_len={toc_len} pyver={pyver} "
          f"pylib={pylib.rstrip(chr(0).encode())!r} pkg_start={pkg_start} toc_pos={toc_pos}")

    os.makedirs(outdir, exist_ok=True)
    rows = []
    off = 0
    while off + 18 <= toc_len:
        entry_len, entry_off, clen, ulen, cflag, tc = struct.unpack("!IIIIBc", data[toc_pos + off:toc_pos + off + 18])
        if entry_len < 18 or off + entry_len > toc_len:
            print("bad TOC entry", off, entry_len)
            break
        name = data[toc_pos + off + 18:toc_pos + off + entry_len].split(b"\0", 1)[0].decode("utf-8", "replace")
        off += entry_len
        raw = data[pkg_start + entry_off:pkg_start + entry_off + clen]
        if cflag:
            try:
                blob = zlib.decompress(raw)
            except zlib.error as exc:
                print(f"decompress fail {name}: {exc}")
                blob = b""
        else:
            blob = raw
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
