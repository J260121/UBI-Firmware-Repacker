import hashlib
import tarfile
from pathlib import Path

root = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
out = root / "upgradeimage_ssh.bin"
control = (root / "_qlb_CONTROL.bin").read_bytes()
kernel = (root / "_qlb_kernel.bin").read_bytes()
rootfs = (root / "_qlb_root_ssh.sqfs").read_bytes()

def add_file(tar, name, data, mode=0o644):
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = mode
    info.uid = info.gid = 0
    info.mtime = 1703724377
    tar.addfile(info, __import__("io").BytesIO(data))

with tarfile.open(out, "w", format=tarfile.GNU_FORMAT) as tar:
    base = tarfile.TarInfo("sysupgrade-mt7981-spim-nand-rfb")
    base.type = tarfile.DIRTYPE
    base.mode = 0o755
    base.uid = base.gid = 0
    base.mtime = 1703724377
    tar.addfile(base)
    add_file(tar, "sysupgrade-mt7981-spim-nand-rfb/CONTROL", control)
    add_file(tar, "sysupgrade-mt7981-spim-nand-rfb/kernel", kernel)
    add_file(tar, "sysupgrade-mt7981-spim-nand-rfb/root", rootfs)

print("out", out, out.stat().st_size)
print("sha256", hashlib.sha256(out.read_bytes()).hexdigest())
with tarfile.open(out) as tar:
    for member in tar.getmembers():
        print(member.name, member.size, oct(member.mode), member.type)
