import sys
import tempfile
from pathlib import Path

root = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
sys.path.insert(0, str(root / "_ubi62_source"))
sys.path.insert(0, str(root / "_ubi62_source" / "vendor"))
sys.path.insert(0, str(root / "_ubi62_source" / "shims"))
import package_store

cache = Path(r"C:\Users\Administrator\Desktop\op逆向\安装包缓存")
ipk = next(cache.glob("*.ipk"))
with tempfile.TemporaryDirectory() as td:
    td = Path(td)
    bundle = package_store.save_bundle(td, "luci-app-passwall",
                                       "https://example.invalid/ipk", ipk, (), print)
    print("bundle", bundle.folder, bundle.package, [p.name for p in bundle.files])
    found = package_store.find_local(td, ipk.name, "",
                                     "aarch64_cortex-a53", "", print)
    print("found", bool(found), found.main.name if found else None)
    print("links", package_store.local_links(td))
    package_store.remember_online(td, found, "https://example.invalid/ipk")
    print("online", package_store.load_online(td))
    package_store.forget_online(td, "luci-app-passwall", "https://example.invalid/ipk")
    print("forgotten", package_store.load_online(td))
    target = found.main
    data = bytearray(target.read_bytes())
    data[-1] ^= 0xFF
    target.write_bytes(data)
    print("after corruption", package_store.find_local(td, ipk.name, "luci-app-passwall",
                                                        "aarch64_cortex-a53", "", print))
