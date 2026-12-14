import io
import shutil
import sys
import tarfile
import tempfile
import types
from pathlib import Path
from types import SimpleNamespace

rootdir = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
sys.path.insert(0, str(rootdir / "_ubi62_source"))
sys.path.insert(0, str(rootdir / "_ubi62_source" / "vendor"))
sys.path.insert(0, str(rootdir / "_ubi62_source" / "shims"))
sys.path.insert(0, str(rootdir / "_ubi62_build"))
import package_store
from app import Application

work = rootdir / "_ubi62_build" / "工作目录" / "cudy_tr3000-256mb-v1-dts-sysupgrade"
if not (work / "rootfs").is_dir():
    raise SystemExit("workspace missing")
with tarfile.open(r"C:\Users\Administrator\Desktop\op逆向\cudy_tr3000-256mb-v1-dts-sysupgrade.bin") as tar:
    image_root = tar.extractfile(next(m for m in tar.getmembers() if m.name.endswith("/root"))).read()

# Build a tiny no-dependency .ipk.
def tgz(files):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return output.getvalue()

control = tgz({"control": b"Package: test-local\nVersion: 1.0\nArchitecture: all\nDepends:\n"})
data = tgz({"etc/test-local": b"hello\n"})
ipk = tgz({"debian-binary": b"2.0\n", "control.tar.gz": control, "data.tar.gz": data})

with tempfile.TemporaryDirectory() as td:
    td = Path(td)
    workcopy = td / "workspace"
    from rootfs_workspace import unpack_workspace
    unpack_workspace(image_root, workcopy, print)
    ipk_path = td / "test-local_1.0_all.ipk"
    ipk_path.write_bytes(ipk)
    cache = td / "cache"
    bundle = package_store.save_bundle(cache, "test-local", "", ipk_path, (), print)

    class Fake:
        image = SimpleNamespace(root=image_root, release={"DISTRIB_ARCH": "aarch64_cortex-a53"})
        work_dir = workcopy
        package_workspace = workcopy
        target_arch = "aarch64_cortex-a53"
        target_kernel = ""
        firmware_family = "openwrt"
        note = staticmethod(print)
        def ensure_package_workspace(self, report=None):
            return self.package_workspace
        def work_temp(self, prefix):
            path = td / (prefix + "tmp")
            path.mkdir()
            return path
        def package_cache_dir(self):
            return cache
        def cleanup_work_temp(self):
            pass

    fake = Fake()
    result = Application.install_package_job(fake, bundle.install_order(), print,
                                             bundle_dir=bundle.folder, offline=True)
    print("result", result)
    print("installed file", (workcopy / "rootfs/etc/test-local").is_file())
    print("status", "test-local" in (workcopy / "rootfs/usr/lib/opkg/status").read_text())
    print("manifest", (bundle.folder / "manifest.json").is_file())
