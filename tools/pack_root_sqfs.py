import subprocess
from pathlib import Path

root = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
tools = root / "_sqfs_ng" / "squashfs-tools-ng-1.3.2-mingw64" / "bin"
tar2sqfs = tools / "tar2sqfs.exe"
out = root / "_qlb_root_ssh.sqfs"
with (root / "_qlb_root_ssh.tar").open("rb") as src:
    result = subprocess.run(
        [str(tar2sqfs), "-c", "xz", "-b", "262144", "-f", "-q", str(out)],
        stdin=src,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
print("exit", result.returncode)
print(result.stdout[-500:])
print(result.stderr[-1000:])
print("out", out.stat().st_size if out.exists() else "missing")
