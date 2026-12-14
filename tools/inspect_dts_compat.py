import sys
from pathlib import Path

root = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
sys.path.insert(0, str(root / "_ubi62_source"))
sys.path.insert(0, str(root / "_ubi62_source" / "vendor"))
sys.path.insert(0, str(root / "_ubi62_source" / "shims"))
from firmware import fdt, strings
from device_tree import Fit

for path in (root / "c" / "flash-partitions" / "06_ubi_0" / "00_kernel.bin", root / "_qlb_kernel.bin"):
    fit = Fit.parse(path.read_bytes())
    _, nodes = fdt(fit.dtb)
    print("====", path)
    print("/", [str(x) for x in strings(nodes["/"].get("compatible", b""))])
    for p, props in nodes.items():
        vals = [str(x) for x in strings(props.get("compatible", b""))]
        if any("mt79" in v or "mt76" in v for v in vals):
            print(p, vals)
