import re
from pathlib import Path

root = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse\_qlb_extract\squashfs-root\www\web")
pat = re.compile(r"ssh|dropbear|telnet|debug|shell|command|exec", re.I)
for path in root.rglob("*"):
    if not path.is_file() or path.stat().st_size > 1_000_000:
        continue
    if path.suffix.lower() not in (".js", ".html", ".css", ".json", ".lua", ".sh"):
        continue
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        continue
    for no, line in enumerate(lines, 1):
        if pat.search(line):
            print(f"{path.relative_to(root)}:{no}: {line.strip()[:220]}")
