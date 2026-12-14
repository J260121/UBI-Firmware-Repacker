import sys
import tarfile
import tempfile
from pathlib import Path

root = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
sys.path.insert(0, str(root / "_ubi62_source"))
sys.path.insert(0, str(root / "_ubi62_source" / "vendor"))
sys.path.insert(0, str(root / "_ubi62_source" / "shims"))
import wifi_support as ws
from firmware import fdt
from device_tree import Fit

for path in Path(r"C:\Users\Administrator\Desktop\op逆向").glob("*tr3000*.bin"):
    try:
        with tarfile.open(path, "r:") as tar:
            member = next((m for m in tar.getmembers() if m.name.endswith("/kernel")), None)
            kernel = tar.extractfile(member).read()
        fit = Fit.parse(kernel)
        _, nodes = fdt(fit.dtb)
        print(path.name, "cpu", ws.detect_cpu(nodes=nodes, kernel=kernel),
              "wifi", ws.detect_wifi(nodes=nodes),
              "target", ws.targets_for(nodes=nodes, kernel=kernel))
        print("root compat", [str(x) for x in __import__("firmware").strings(nodes["/"].get("compatible", b""))])
    except Exception as error:
        print(path.name, "error", error)
