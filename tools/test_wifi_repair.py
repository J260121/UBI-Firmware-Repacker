import subprocess
import sys
import tempfile
from pathlib import Path

root = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
sys.path.insert(0, str(root / "_ubi62_source"))
sys.path.insert(0, str(root / "_ubi62_source" / "vendor"))
sys.path.insert(0, str(root / "_ubi62_source" / "shims"))
import wifi_support as ws

dtc = root / "_ubi62_unpacked" / "dts-tools_dtc.exe"
source = b"""/dts-v1/;
/ {
    compatible = "test,board", "mediatek,mt7986a";
    model = "test";
    consys@10000000 { compatible = "mediatek,mt7981-consys"; };
    pcie@11280000 { compatible = "mediatek,mt7986-pcie"; };
    wifi@18000000 { compatible = "mediatek,mt7981-wmac"; };
};
"""
with tempfile.TemporaryDirectory() as td:
    p = Path(td) / "test.dts"
    p.write_bytes(source)
    out = Path(td) / "test.dtb"
    result = subprocess.run([str(dtc), "-I", "dts", "-O", "dtb", "-o", str(out), str(p)],
                            capture_output=True)
    print("dtc", result.returncode, result.stderr[:200])
    dtb = out.read_bytes()
    print("before", ws.detect_cpu(nodes=__import__("firmware").fdt(dtb)[1]) if False else "", len(dtb))
    fixed, changed = ws.repair_wifi_dtb(dtb, print)
    print("changed", changed, "mt7981-wmac", fixed.count(b"mt7981-wmac"), "mt7986-wmac", fixed.count(b"mt7986-wmac"), "mt7981-consys", fixed.count(b"mt7981-consys"))
    _, nodes = __import__("firmware").fdt(fixed)
    print("after cpu", ws.detect_cpu(nodes=nodes), "wifi", ws.detect_wifi(nodes=nodes))
