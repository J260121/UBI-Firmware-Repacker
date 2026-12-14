import struct
import sys
from pathlib import Path

root = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
sys.path.insert(0, str(root / "_vendor_py" / "vendor"))
from PySquashfsImage import SquashFsImage

path = root / "_qlb_root_ssh.sqfs"
data = path.read_bytes()
vals = struct.unpack_from("<IIIIIHHHHHHQqQQQQQQ", data, 0)
print("superblock", vals[:14])
with SquashFsImage.from_file(path) as image:
    for name in ("etc/config/dropbear", "etc/shadow", "usr/sbin/dropbear", "etc/init.d/dropbear"):
        entry = image.select("/" + name)
        print(name, entry.size if entry else None, entry.mode if entry else None)
        if entry and name in ("etc/config/dropbear", "etc/shadow"):
            print(entry.read_bytes()[:300])
    for name in ("etc/rc.d/S19dropbear", "usr/bin/ssh", "usr/bin/scp"):
        entry = image.select("/" + name)
        print("link", name, entry.linkname if entry else None, entry.is_symlink if entry else None)
