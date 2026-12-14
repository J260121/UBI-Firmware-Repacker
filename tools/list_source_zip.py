import os, sys, zipfile
from pathlib import Path

u = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse\_unpacked")
z = zipfile.ZipFile(u / "repacker-source.zip")
print("entries:", len(z.namelist()))
for n in z.namelist():
    info = z.getinfo(n)
    print(f"{info.file_size:>10}  {n}")
