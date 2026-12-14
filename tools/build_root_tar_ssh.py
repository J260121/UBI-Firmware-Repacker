import io
import tarfile
from pathlib import Path

rootfs_tar = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse\_qlb_root.tar")
output_tar = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse\_qlb_root_ssh.tar")
pkg = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse\_dropbear_pkg")

root_hash = "$6$OsZVq1NLrXsqS.1Z$ZVaQREWpn.Q8Lde00y1letm7DCwhF5mF/f8zVe.csT/BDjBcG/04TE5bhZU/RrbtxAw1bs.ke/7W.3KrqlXJ2."
config = b"""config dropbear
\toption PasswordAuth 'on'
\toption RootPasswordAuth 'on'
\toption RootLogin 'on'
\toption Port '22'
\toption enable '1'
\toption mdns '0'
"""

files = {
    "usr/sbin/dropbear": (pkg / "usr/sbin/dropbear").read_bytes(),
    "etc/init.d/dropbear": (pkg / "etc/init.d/dropbear").read_bytes(),
    "etc/config/dropbear": config,
    "lib/preinit/99_10_failsafe_dropbear": (pkg / "lib/preinit/99_10_failsafe_dropbear").read_bytes(),
}
links = {
    "usr/bin/dbclient": "../sbin/dropbear",
    "usr/bin/dropbearkey": "../sbin/dropbear",
    "usr/bin/ssh": "../sbin/dropbear",
    "usr/bin/scp": "../sbin/dropbear",
    "etc/rc.d/S19dropbear": "../init.d/dropbear",
}
replace = set(files) | set(links) | {"etc/shadow"}

with tarfile.open(rootfs_tar, "r:") as src, tarfile.open(output_tar, "w", format=tarfile.GNU_FORMAT) as dst:
    for member in src:
        name = member.name.lstrip("./")
        if name in replace:
            continue
        dst.addfile(member, src.extractfile(member) if member.isreg() else None)

    def add_dir(name, mode=0o755):
        info = tarfile.TarInfo(name)
        info.type = tarfile.DIRTYPE
        info.mode = mode
        info.uid = info.gid = 0
        info.mtime = 1703724377
        dst.addfile(info)

    def add_file(name, data, mode=0o644):
        info = tarfile.TarInfo(name)
        info.size = len(data)
        info.mode = mode
        info.uid = info.gid = 0
        info.mtime = 1703724377
        dst.addfile(info, io.BytesIO(data))

    def add_link(name, target):
        info = tarfile.TarInfo(name)
        info.type = tarfile.SYMTYPE
        info.linkname = target
        info.mode = 0o777
        info.uid = info.gid = 0
        info.mtime = 1703724377
        dst.addfile(info)

    add_dir("etc/dropbear", 0o700)
    for name, data in files.items():
        add_file(name, data, 0o755 if name in {"usr/sbin/dropbear", "etc/init.d/dropbear", "lib/preinit/99_10_failsafe_dropbear"} else 0o644)
    for name, target in links.items():
        add_link(name, target)

    # Replace root line in /etc/shadow.
    with tarfile.open(rootfs_tar, "r:") as src2:
        shadow = src2.extractfile("etc/shadow").read().decode("utf-8", "replace")
    lines = []
    for line in shadow.splitlines():
        if line.startswith("root:"):
            parts = line.split(":")
            parts[1] = root_hash
            line = ":".join(parts)
        lines.append(line)
    add_file("etc/shadow", ("\n".join(lines) + "\n").encode(), 0o640)

print("written", output_tar, output_tar.stat().st_size)
