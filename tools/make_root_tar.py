import subprocess
import tarfile
from pathlib import Path

root = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
sqfs2tar = root / "_sqfs_ng" / "squashfs-tools-ng-1.3.2-mingw64" / "bin" / "sqfs2tar.exe"
tar_path = root / "_qlb_root.tar"
with tar_path.open("wb") as out:
    result = subprocess.run([str(sqfs2tar), str(root / "_qlb_root.bin")], stdout=out, stderr=subprocess.PIPE)
print("exit", result.returncode, result.stderr[:500])
print("size", tar_path.stat().st_size)
with tarfile.open(tar_path, "r:") as tar:
    members = tar.getmembers()
    print("members", len(members))
    for member in members:
        if member.name in ("etc", "etc/", "./etc/", "etc/shadow", "./etc/shadow", "etc/config", "etc/init.d", "etc/rc.d"):
            print(member.name, member.size, member.mode, member.type, member.linkname)
    for member in members[:20]:
        print(member.name, member.size, member.type, member.linkname)
