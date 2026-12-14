import sys
import tarfile
import tempfile
from pathlib import Path

rootdir = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
sys.path.insert(0, str(rootdir / "_ubi62_source"))
sys.path.insert(0, str(rootdir / "_ubi62_source" / "vendor"))
sys.path.insert(0, str(rootdir / "_ubi62_source" / "shims"))
sys.path.insert(0, str(rootdir / "_ubi62_build"))
import forced_settings as f
from firmware import SquashFsImage

source = Path(r"C:\Users\Administrator\Desktop\op逆向\ikuai_q6000-emmc-sysupgrade-993aa807c7e547a1a0ccc257dc7b081f.bin")
with tarfile.open(source) as tar:
    root = tar.extractfile(next(m for m in tar.getmembers() if m.name.endswith("/root"))).read()
with tempfile.TemporaryDirectory(dir=str(rootdir)) as td:
    out = f.apply_forced(root, Path(td), print)
    print("size", len(root), "->", len(out))
    with SquashFsImage.from_bytes(out) as fs:
        for name in ("etc/banner", "etc/shadow", "etc/config/dropbear",
                     "etc/uci-defaults/zzzzzz-force-lan-password-banner"):
            node = fs.select("/" + name)
            print(name, bool(node and node.is_file), node.size if node else None)
            if node and name in ("etc/banner", "etc/config/dropbear"):
                print(node.read_text(errors="replace")[:300])
