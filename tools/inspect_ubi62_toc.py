import struct
from pathlib import Path

exe = Path(r"C:\Users\Administrator\Desktop\op逆向\UBI-Firmware-Repacker-x64-full-ubi62.exe")
data = exe.read_bytes()
MAGIC = b"MEI\014\013\012\013\016"
pos = data.rfind(MAGIC)
cookie = struct.unpack("!8sIIII64s", data[pos:pos + 88])
pkg_len, toc_off, toc_len, pyver, pylib = cookie[1:]
pkg_start = pos + 88 - pkg_len
toc_pos = pkg_start + toc_off
print("cookie", pos, "pkg", pkg_len, "toc", toc_off, toc_len, "py", pyver, "pkg_start", pkg_start, "toc_pos", toc_pos)
print("bytes", data[toc_pos:toc_pos + 64].hex())
off = 0
for i in range(5):
    if off + 18 > toc_len:
        break
    entry_len, entry_off, clen, ulen, cflag, tc = struct.unpack("!IIIIBc", data[toc_pos + off:toc_pos + off + 18])
    name = data[toc_pos + off + 18:toc_pos + off + entry_len].split(b"\0", 1)[0]
    print(i, "off", off, "len", entry_len, "off", entry_off, "clen", clen, "ulen", ulen, "cflag", cflag, "tc", tc, "name", name)
    off += entry_len
print("end", off, "toc_len", toc_len)
