import zipfile
from pathlib import Path

root = Path(__file__).resolve().parent
out = root / 'repacker-source.zip'
skip_dirs = {'sqfs-tools', 'dts-tools', 'build', 'dist', '__pycache__'}
with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as z:
    for path in sorted(root.rglob('*')):
        rel = path.relative_to(root)
        if path.is_dir():
            continue
        if rel.parts and (rel.parts[0] in skip_dirs or rel.parts[0].startswith('_MEI')):
            continue
        if path.name == 'repacker-source.zip':
            continue
        if '__pycache__' in rel.parts:
            continue
        z.write(path, rel.as_posix())
print('wrote', out, out.stat().st_size)
