import os
import re
from pathlib import Path

root = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse\_qlb_extract\squashfs-root")
patterns = re.compile(rb"dropbear|telnetd|telnet|ssh|debug|shell|oraybox|backdoor|developer|factory", re.I)
hits = []
for dirpath, dirnames, filenames in os.walk(root):
    for name in filenames:
        path = Path(dirpath) / name
        try:
            size = path.stat().st_size
            if size > 4_000_000:
                continue
            data = path.read_bytes()
        except OSError:
            continue
        if not patterns.search(data):
            continue
        if b"\x00" in data[:1024] and not path.suffix.lower() in (".sh", ".lua", ".js", ".json", ".conf", ".config"):
            # still report binary names only
            hits.append((str(path.relative_to(root)), size, "binary", ""))
            continue
        for line_no, line in enumerate(data.splitlines(), 1):
            if patterns.search(line):
                text = line.decode("utf-8", "replace").strip()
                hits.append((str(path.relative_to(root)), size, line_no, text[:220]))
for item in hits[:300]:
    print(item)
print("total", len(hits))
