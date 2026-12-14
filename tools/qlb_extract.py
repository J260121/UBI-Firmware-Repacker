import os
import tarfile
from pathlib import Path

src = Path(r"E:\Router\normall\QLB_4pro\官方\upgradeimage.bin")
outdir = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
with tarfile.open(src, "r:") as tar:
    for member in tar.getmembers():
        print(member.name, member.size)
    base = "sysupgrade-mt7981-spim-nand-rfb/"
    for name in ("kernel", "root", "CONTROL", "config-backup.tar.gz"):
        try:
            handle = tar.extractfile(base + name)
            data = handle.read() if handle else b""
            target = outdir / ("_qlb_" + name.replace(".", "_") + ".bin")
            target.write_bytes(data)
            print(name, len(data), data[:16].hex(), target)
        except Exception as error:
            print(name, error)
