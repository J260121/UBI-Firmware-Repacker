import sys
from pathlib import Path

root = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
sys.path.insert(0, str(root / "_ubi62_source"))
sys.path.insert(0, str(root / "_ubi62_source" / "vendor"))
sys.path.insert(0, str(root / "_ubi62_source" / "shims"))

import wifi_support as ws
from device_tree import Fit
from firmware import fdt

fit = Fit.parse((root / "_qlb_kernel.bin").read_bytes())
_, nodes = fdt(fit.dtb)
rootfs = (root / "_qlb_root.bin").read_bytes()
# Do not touch the network in this smoke test.
ws._kmod_index = lambda *args, **kwargs: None

files, remove, target = ws.plan_wifi_files(rootfs, fit.dtb, report=print, release={
    "DISTRIB_RELEASE": "21.02-SNAPSHOT",
    "DISTRIB_TARGET": "mediatek/mt7981",
    "DISTRIB_ARCH": "aarch64_cortex-a53",
})
print("target", target)
print("files", list(files)[:10], "remove", list(remove)[:10])
