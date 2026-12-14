import struct, zlib

f = r"C:\Users\Administrator\Desktop\op逆向\18UBI-Firmware-Repacker-x64.exe"
d = open(f, "rb").read()
pos = d.rfind(b"MEI\014\013\012\013\016")
pkg_len, toc_off, toc_len, pyver = struct.unpack("!IIII", d[pos+8:pos+24])
toc_pos = pos - toc_len
start = pos + 88 - pkg_len
print("start", start, "toc", toc_pos, "check", start + toc_off == toc_pos, d[start:start+4].hex())
o = 0
for i in range(6):
    el, off, clen, ulen, cflag, tc = struct.unpack("!IIIIBc", d[toc_pos+o:toc_pos+o+18])
    name = d[toc_pos+o+18:toc_pos+o+el].split(b"\0")[0].decode()
    raw = d[start+off:start+off+clen]
    ok = False
    if cflag:
        try:
            blob = zlib.decompress(raw); ok = len(blob) == ulen
        except Exception as e:
            blob = b""; ok = repr(e)
    print(i, el, off, clen, ulen, cflag, tc, name, ok)
    o += el
