import sys
from pathlib import Path

root = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
sys.path.insert(0, str(root / "_ubi62_source"))
sys.path.insert(0, str(root / "_ubi62_source" / "vendor"))
sys.path.insert(0, str(root / "_ubi62_source" / "shims"))

import wifi_support as ws
from firmware import fdt
from device_tree import Fit

samples = {
    "TR3000": root / "c/flash-partitions" / "06_ubi_0" / "00_kernel.bin",
    "QLB": root / "_qlb_kernel.bin",
}
for name, path in samples.items():
    if not path.is_file():
        print(name, "missing")
        continue
    fit = Fit.parse(path.read_bytes())
    _, nodes = fdt(fit.dtb)
    print(name, "cpu", ws.detect_cpu(nodes=nodes, kernel=path.read_bytes()),
          "wifi", ws.detect_wifi(nodes=nodes),
          "target", ws.targets_for(nodes=nodes, kernel=path.read_bytes()))

# Explicit simulated migrations.
def nodes(compat, wifi=None):
    result = {"/": {"compatible": compat.encode() + b"\0"}}
    if wifi:
        result["/soc/wifi@18000000"] = {"compatible": wifi.encode() + b"\0"}
    return result

for cpu, wifi in (("mediatek,mt7981", "mediatek,mt7981-wmac"),
                  ("mediatek,mt7986a", "mediatek,mt7986-wmac"),
                  ("mediatek,mt7986a", "mediatek,mt7915e")):
    n = nodes(cpu, wifi)
    print(cpu, wifi, "=>", ws.detect_cpu(nodes=n), ws.detect_wifi(nodes=n),
          ws.targets_for(nodes=n))
