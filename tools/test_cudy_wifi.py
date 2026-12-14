import sys
import tarfile
from pathlib import Path

root = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
sys.path.insert(0, str(root / "_ubi62_source"))
sys.path.insert(0, str(root / "_ubi62_source" / "vendor"))
sys.path.insert(0, str(root / "_ubi62_source" / "shims"))
from firmware import SquashFsImage, fdt
from device_tree import Fit
import wifi_support as ws

path = Path(r"C:\Users\Administrator\Desktop\op逆向\cudy_tr3000-256mb-v1-dts-sysupgrade.bin")
with tarfile.open(path) as tar:
    kernel = tar.extractfile(next(m for m in tar.getmembers() if m.name.endswith("/kernel"))).read()
    rootfs = tar.extractfile(next(m for m in tar.getmembers() if m.name.endswith("/root"))).read()
fit = Fit.parse(kernel)
_, nodes = fdt(fit.dtb)
print("cpu", ws.detect_cpu(nodes=nodes), "wifi", ws.detect_wifi(nodes=nodes))
with SquashFsImage.from_bytes(rootfs) as fs:
    folder = fs.select("/lib/firmware/mediatek")
    print("firmware dir", bool(folder and folder.is_dir))
    if folder and folder.is_dir:
        for node in folder:
            print(node.name, node.size)
ws._kmod_index=lambda *a, **k: None
files, remove, target = ws.plan_wifi_files(rootfs, fit.dtb, report=print, release={})
print("target", target, "files", list(files)[:5], "remove", list(remove)[:10])
