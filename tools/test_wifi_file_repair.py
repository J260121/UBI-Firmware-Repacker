import io
import sys
import tarfile
import tempfile
from pathlib import Path

rootdir = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
sys.path.insert(0, str(rootdir / "_ubi62_source"))
sys.path.insert(0, str(rootdir / "_ubi62_source" / "vendor"))
sys.path.insert(0, str(rootdir / "_ubi62_source" / "shims"))
import wifi_support as ws
import opkg_feed


def tgz(files):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


with tempfile.TemporaryDirectory() as td:
    td = Path(td)
    root = td / "rootfs"
    fw = root / "lib/firmware/mediatek"
    fw.mkdir(parents=True)
    (fw / "mt7981_wa.bin").write_bytes(b"old")
    data = tgz({"lib/firmware/mediatek/mt7986_wa.bin": b"new"})
    ipk = tgz({"debian-binary": b"2.0\n", "data.tar.gz": data})
    package = td / "fake.ipk"
    package.write_bytes(ipk)
    ws._kmod_index = lambda *args, **kwargs: object()
    original = opkg_feed.download
    opkg_feed.download = lambda packages, cache, report: [str(package)]
    try:
        files, remove, _ = ws.plan_wifi_files(
            root, (rootdir / "tools/test_wifi.dtb").read_bytes(),
            report=print, cache_dir=td / "cache",
            release={"DISTRIB_RELEASE": "24.10.4", "DISTRIB_TARGET": "mediatek/filogic",
                     "DISTRIB_ARCH": "aarch64_cortex-a53"})
        print("files", sorted(files), "remove", sorted(remove))
    finally:
        opkg_feed.download = original
