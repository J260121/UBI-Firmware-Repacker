import shutil
import zipfile
from pathlib import Path

root = Path(__file__).resolve().parent.parent
src = root / "_feedfix_source"
unpacked = root / "_feedfix_unpacked"
build = root / "_feedfix_build"
if build.exists():
    shutil.rmtree(build)
build.mkdir()
for item in src.iterdir():
    if item.name in {"__pycache__", "UBI-Firmware-Repacker.log"}:
        continue
    if item.is_dir():
        shutil.copytree(item, build / item.name)
    else:
        shutil.copy2(item, build / item.name)
for prefix, folder in (("sqfs-tools_", "sqfs-tools"), ("dts-tools_", "dts-tools")):
    target = build / folder
    target.mkdir()
    if unpacked.is_dir():
        for item in unpacked.iterdir():
            if item.name.startswith(prefix):
                shutil.copy2(item, target / item.name.removeprefix(prefix))
    elif (root / folder).is_dir():
        shutil.copytree(root / folder, target, dirs_exist_ok=True)
with zipfile.ZipFile(build / "repacker-source.zip", "w", zipfile.ZIP_DEFLATED) as archive:
    skip = {"dist", "build", "_pyinstaller", "sqfs-tools", "dts-tools", "工作目录", "安装包缓存", ".tmp", "__pycache__"}
    for path in build.rglob("*"):
        if not path.is_file() or path.name == "repacker-source.zip":
            continue
        if any(part in skip for part in path.parts):
            continue
        archive.write(path, path.relative_to(build).as_posix())
print("build", build, (build / "repacker-source.zip").stat().st_size)
