import urllib.request
import zipfile
from pathlib import Path

root = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
url = "https://infraroot.at/pub/squashfs/windows/squashfs-tools-ng-1.3.2-mingw64.zip"
data = urllib.request.urlopen(url, timeout=60).read()
target = root / "_sqfs_ng"
target.mkdir(exist_ok=True)
(path := root / "_sqfs_ng.zip").write_bytes(data)
with zipfile.ZipFile(path) as archive:
    archive.extractall(target)
print("downloaded", len(data))
for item in target.rglob("*"):
    if item.is_file():
        print(item.relative_to(target), item.stat().st_size)
