import shutil
import zipfile
from pathlib import Path

root = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
src = root / "_ubi62_source"
unpacked = root / "_ubi62_unpacked"
build = root / "_ubi62_build"
if build.exists():
    shutil.rmtree(build)
build.mkdir()

# Python source, vendor packages, shims and licenses.
for item in src.iterdir():
    if item.name in {"__pycache__", "UBI-Firmware-Repacker.log", "使用说明-完全解包版.txt"}:
        continue
    if item.is_dir():
        shutil.copytree(item, build / item.name)
    else:
        shutil.copy2(item, build / item.name)

# Bundled native tools: the CArchive flattens backslashes to underscores.
sqfs = build / "sqfs-tools"
sqfs.mkdir()
for item in unpacked.iterdir():
    if item.name.startswith("sqfs-tools_"):
        shutil.copy2(item, sqfs / item.name.removeprefix("sqfs-tools_"))
dts = build / "dts-tools"
dts.mkdir()
for item in unpacked.iterdir():
    if item.name.startswith("dts-tools_"):
        shutil.copy2(item, dts / item.name.removeprefix("dts-tools_"))

# Source archive shipped with the GPL build.
with zipfile.ZipFile(build / "repacker-source.zip", "w", zipfile.ZIP_DEFLATED) as archive:
    for path in build.rglob("*"):
        if not path.is_file() or path.name == "repacker-source.zip":
            continue
        if any(part in {"__pycache__", "dist", "build"} for part in path.parts):
            continue
        archive.write(path, path.relative_to(build).as_posix())

print("build tree", build)
for item in sorted(build.iterdir()):
    print(item.name, item.stat().st_size if item.is_file() else "dir")
