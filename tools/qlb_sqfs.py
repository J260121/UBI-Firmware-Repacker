import struct
from pathlib import Path

p = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse\_qlb_root.bin")
data = p.read_bytes()
vals = struct.unpack_from("<IIIIIHHHHHHQqQQQQQQ", data, 0)
print(vals)
print("compression", vals[5], "block", vals[3], "bytes_used", vals[12], "size", len(data))
