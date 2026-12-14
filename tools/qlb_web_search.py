import os
import re
from pathlib import Path

root = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse\_qlb_extract\squashfs-root")
needles = re.compile(rb"os\.execute|luci\.sys\.exec|io\.popen|popen\(|system\(|exec\(|telnetd|dropbear|ssh", re.I)
for dirpath, _, filenames in os.walk(root):
    for name in filenames:
        if not name.endswith((".lua", ".sh", ".js", ".cgi", ".conf", ".ini")):
            continue
        path = Path(dirpath) / name
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if not needles.search(data):
            continue
        rel = str(path.relative_to(root))
        for no, line in enumerate(data.splitlines(), 1):
            if needles.search(line):
                print(f"{rel}:{no}: {line.decode('utf-8', 'replace').strip()[:240]}")
