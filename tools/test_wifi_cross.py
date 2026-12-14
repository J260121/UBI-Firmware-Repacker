import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

root = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
sys.path.insert(0, str(root / "_ubi62_source"))
sys.path.insert(0, str(root / "_ubi62_source" / "vendor"))
sys.path.insert(0, str(root / "_ubi62_source" / "shims"))
import wifi_support as ws
import opkg_feed

# Cudy TR3000 rootfs (MT7981) and a synthetic target DTB whose CPU is MT7986
# but whose built-in Wi-Fi compatible is still MT7981.
src = Path(r"C:\Users\Administrator\Desktop\op逆向\cudy_tr3000-256mb-v1-dts-sysupgrade.bin")
with tarfile.open(src) as tar:
    rootfs = tar.extractfile(next(m for m in tar.getmembers() if m.name.endswith("/root"))).read()
dts = b"""/dts-v1/;
/ {
    #address-cells = <1>;
    #size-cells = <1>;
    compatible = "test,mt7986-board", "mediatek,mt7986a";
    model = "test";
    consys@10000000 { reg = <0x10000000 0x1000>; compatible = "mediatek,mt7981-consys"; };
};
"""
dtc = root / "_ubi62_unpacked" / "dts-tools_dtc.exe"
dtb = (root / "tools" / "test_wifi.dtb").read_bytes()

fixed, changed = ws.repair_wifi_dtb(dtb, print)
print("repair changed", changed, "cpu/wifi", ws.detect_cpu(nodes=__import__("firmware").fdt(fixed)[1]),
      ws.detect_wifi(nodes=__import__("firmware").fdt(fixed)[1]))

cache = Path(r"C:\Users\Administrator\Desktop\op逆向\安装包缓存")
pkgfile = next(cache.glob("kmod-mt7986-firmware*.ipk"))
pkg = opkg_feed.FeedPackage("kmod-mt7986-firmware", "test", "aarch64_cortex-a53", pkgfile.name, [], [], str(cache))
ws._kmod_index = lambda *args, **kwargs: pkg
files, remove, target = ws.plan_wifi_files(rootfs, fixed, cache_dir=cache, report=print, release={
    "DISTRIB_RELEASE": "24.10.4",
    "DISTRIB_TARGET": "mediatek/filogic",
    "DISTRIB_ARCH": "aarch64_cortex-a53",
})
print("target", target)
print("files", sorted(files))
print("remove", sorted(remove))
