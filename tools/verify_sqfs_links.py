import sys
from pathlib import Path

root = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
sys.path.insert(0, str(root / "_vendor_py" / "vendor"))
from PySquashfsImage import SquashFsImage

with SquashFsImage.from_file(root / "_qlb_root_ssh.sqfs") as image:
    for name in ("etc/rc.d/S19dropbear", "usr/bin/ssh", "usr/bin/scp", "usr/bin/dbclient", "usr/bin/dropbearkey"):
        entry = image.select("/" + name)
        print(name, "exists", entry is not None, "symlink", entry.is_symlink if entry else None,
              "target", entry.readlink() if entry and entry.is_symlink else None,
              "mode", oct(entry.mode) if entry else None)
