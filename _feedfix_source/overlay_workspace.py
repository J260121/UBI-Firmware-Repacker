"""把 rootfs_data（UBIFS 覆盖层）导出到工作目录，便于查看/编辑。

rootfs（squashfs）是只读底层，设备运行后的配置修改、新增文件都在
rootfs_data 的 upper/ 目录里；只解包 rootfs 会“缺少”这些文件。
"""
from __future__ import annotations

import stat
from pathlib import Path

import cancel
from ubi import require

FOLDER = "rootfs_data"
NOTE = "说明.txt"

README = """这个目录是 rootfs_data（UBIFS 覆盖层）的 upper/ 内容。

  * 设备运行后改过的配置（/etc/config/* 等）都在这里，不在 squashfs 里；
  * 这里列出的文件会覆盖 rootfs 里的同名文件；
  * whiteouts.txt 记录被删除的文件（overlay 的删除标记）；
  * 本目录只用于查看/编辑，二次打包默认只重打包 rootfs（squashfs）；
    若要把某个文件写进固件，请把它复制到 rootfs 对应路径后再打包。
"""


def export_overlay(image, destination, report) -> int:
    if image.ubi is None or not image.overlay_present():
        return 0
    from firmware import overlay_path
    from ubireader.ubi_io import ubi_file
    from ubireader.ubifs import ubifs, walk
    from ubireader.ubifs.misc import process_reg_file

    import tempfile

    cancel.check()
    with tempfile.TemporaryDirectory(prefix=".ubi-overlay-", dir=str(Path(destination).parent)) as folder:
        temp = Path(folder)
        report("正在读取 rootfs_data 覆盖层（UBIFS）…")
        source = overlay_path(image, temp, report)
        reader = ubi_file(str(source), image.ubi.geometry.leb)
        fs = ubifs(reader)
        master = fs.master_node
        require(master is not None, "UBIFS 主节点缺失。")
        inodes: dict = {}
        bad: list = []
        walk.index(fs, master.root_lnum, master.root_offs, inodes, bad)
        require(not bad, "UBIFS 索引存在坏块。")

        def find(parent, name):
            return next((d.inum for d in inodes.get(parent, {}).get("dent", [])
                         if d.name == name), None)

        upper = find(1, "upper")
        if upper is None:
            report("rootfs_data 里没有 upper/，跳过覆盖层导出。")
            return 0

        out_root = Path(destination) / FOLDER
        out_root.mkdir(parents=True, exist_ok=True)
        whiteouts: list[str] = []
        count = 0

        def emit(inum, prefix):
            nonlocal count
            for dent in inodes.get(inum, {}).get("dent", []):
                cancel.check()
                name = dent.name
                if name in (".", "..") or "\\" in name:
                    continue
                rel = f"{prefix}/{name}" if prefix else name
                node = inodes.get(dent.inum)
                if node is None:
                    continue
                ino = node["ino"]
                mode = ino.mode
                target = out_root.joinpath(*rel.split("/"))
                if stat.S_ISDIR(mode):
                    target.mkdir(parents=True, exist_ok=True)
                    emit(dent.inum, rel)
                elif stat.S_ISREG(mode):
                    target.parent.mkdir(parents=True, exist_ok=True)
                    data = process_reg_file(fs, node, rel, inodes)
                    target.write_bytes(data)
                    count += 1
                elif stat.S_ISLNK(mode):
                    target.parent.mkdir(parents=True, exist_ok=True)
                    link = ino.data.rstrip(b"\0").decode("utf-8", "replace")
                    target.write_text(f"SYMLINK -> {link}\n", encoding="utf-8")
                    count += 1
                elif stat.S_ISCHR(mode) and ino.data[:4] == b"\0\0\0\0":
                    whiteouts.append(rel)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(f"SPECIAL mode={oct(mode)} size={ino.size}\n", encoding="utf-8")
                    count += 1

        emit(upper, "")
        (out_root / NOTE).write_text(README, encoding="utf-8")
        if whiteouts:
            (out_root / "whiteouts.txt").write_text(
                "\n".join(whiteouts) + "\n", encoding="utf-8")
        try:
            fs.file.close()
        except Exception:
            pass
        try:
            reader.close()
        except Exception:
            pass
    report(f"已导出 rootfs_data 覆盖层：{count} 个条目，{len(whiteouts)} 个删除标记。")
    return count
