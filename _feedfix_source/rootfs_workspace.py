"""Round-trip SquashFS through a Windows-editable directory (full mode).

与旧版不同：这里做“完全解包”，不再把符号链接、设备节点、fifo、以及
Windows 不允许的文件名隐藏到 JSON 里，而是：

* 普通文件/目录：原样落盘；
* 符号链接：写成可见的占位文本文件（`type=symlink` + `target=...`）；
* 字符/块设备、fifo：写成占位文本文件（`type=chardev` 等 + major/minor）；
* Windows 非法文件名：用 %XX 编码改名落盘，并在清单里记录原名；
* 所有映射都写进 rootfs-project.json，二次打包时完整还原。

占位文件可以直接编辑（例如修改符号链接 target），打包时按新值生成。
"""
from copy import copy
import hashlib
import json
from pathlib import Path
import re
import shutil
import stat
import struct
import tarfile
import tempfile

import squashfs_config as sq
import cancel
from ubi import require

MANIFEST = "rootfs-project.json"
VERSION = 2
MAX_FILES = 200000
MAX_BYTES = 2 * 1024**3
INVALID = re.compile(r'[<>:"\\|?*\x00-\x1f]')
RESERVED = re.compile(r'(?i)(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?$')
PLACEHOLDER = "# UBI-Firmware-Repacker full-unpack placeholder v2"
SPECIAL_TYPES = ("symlink", "chardev", "blockdev", "fifo", "other")

README = """这个目录是 UBI Firmware Repacker 的“完全解包”结果。

rootfs/                       SquashFS 根文件系统（所有条目都已落盘）
rootfs-project.json           解包清单（原名、特殊条目类型等，请勿删除）

关于占位文件（重要）：
  * 符号链接、字符/块设备、fifo 在 Windows 上无法直接创建，
    因此这里用“同名文本文件”表示，内容类似：

        # UBI-Firmware-Repacker full-unpack placeholder v2
        type=symlink
        target=../bin/busybox
        mode=41471

  * 修改 target/major/minor 后，二次打包会按新值生成对应条目；
  * 删除占位文件 = 删除该条目；
  * 普通文件/目录与 Linux 下相同，可直接新增、修改、删除。

注意：rootfs-project.json 必须与源固件匹配；换固件后请重新解包。
"""


def tar_path(name):
    name = name.removeprefix("./").rstrip("/")
    if name in ("", "."):
        return "."
    require(all(p not in ("", ".", "..") and "\\" not in p for p in name.split("/")),
            f"根文件系统有异常路径：{name}")
    return name


def windows_name(part):
    return not (INVALID.search(part) or RESERVED.fullmatch(part) or part.endswith((".", " ")))


def _encode_part(part):
    out = "".join(ch if (ord(ch) >= 32 and ch not in '<>:"\\|?*') else
                  f"%{ord(ch):02X}" for ch in part)
    if out in ("", ".", ".."):
        out = "_"
    if RESERVED.fullmatch(out):
        out = "_" + out
    while out.endswith((" ", ".")):
        out = out[:-1] + f"%{ord(out[-1]):02X}"
    return out


def _unique(visible, used):
    """对完整相对路径做大小写不敏感去重（重名时在文件名后加 ~N）。"""
    if visible.casefold() not in used:
        used.add(visible.casefold())
        return visible
    parent, _, base = visible.rpartition("/")
    stem, dot, ext = base.rpartition(".")
    head = stem if dot else base
    suffix = ("." + ext) if dot else ""
    index = 2
    while True:
        name = f"{head}~{index}{suffix}"
        candidate = f"{parent}/{name}" if parent else name
        if candidate.casefold() not in used:
            used.add(candidate.casefold())
            return candidate
        index += 1


def _special_type(member):
    if member.issym():
        return "symlink"
    if member.ischr():
        return "chardev"
    if member.isblk():
        return "blockdev"
    if member.isfifo():
        return "fifo"
    return "other"


def _placeholder(member):
    kind = _special_type(member)
    lines = [
        PLACEHOLDER,
        "# 这是 Linux 特殊条目的占位文件；修改 target/major/minor 后二次打包生效。",
        "# 删除本文件 = 删除该条目。",
        f"type={kind}",
    ]
    if kind == "symlink":
        lines.append(f"target={member.linkname}")
    elif kind in ("chardev", "blockdev"):
        lines += [f"major={member.devmajor}", f"minor={member.devminor}"]
    elif kind == "other":
        lines.append(f"tar_type={member.type}")
        if member.linkname:
            lines.append(f"linkname={member.linkname}")
    lines += [f"mode={member.mode}", f"uid={member.uid}", f"gid={member.gid}",
              f"mtime={int(member.mtime)}"]
    return "\n".join(lines) + "\n"


def _parse_placeholder(path):
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        require(False, f"无法读取占位文件 {path.name}：{error}")
    data = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        data[key.strip()] = value.strip()
    return data


def source_archive(root, temp):
    image = temp / "source.sqfs"
    image.write_bytes(root)
    sq.unpack(temp, image.name, "source.tar")
    return temp / "source.tar"


def entries(tar):
    members = {}
    for member in tar:
        name = tar_path(member.name)
        require(name not in members and len(members) < MAX_FILES, "根文件系统条目重复或过多。")
        members[name] = member
    return members


def digest_root(root):
    return hashlib.sha256(root).hexdigest()


def _member_bytes(tar, members, member):
    if member.isreg():
        with tar.extractfile(member) as stream:
            return stream.read()
    if member.islnk():
        target = members.get(tar_path(member.linkname))
        require(target is not None, f"硬链接目标缺失：{member.name}")
        return _member_bytes(tar, members, target)
    return None


def unpack_workspace(root, destination, report):
    destination = destination.resolve()
    require(not destination.exists(), "请选择一个新建的工作目录名称。")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".ubi-unpack-", dir=str(destination.parent)) as folder:
        temp = Path(folder)
        stage = temp / "project"
        files = stage / "rootfs"
        files.mkdir(parents=True)
        report("正在完整解包 SquashFS（含符号链接、设备节点等特殊条目）…")
        details = {}
        with tarfile.open(source_archive(root, temp), "r:") as tar:
            members = entries(tar)
            order = sorted((n for n in members if n != "."),
                           key=lambda n: (n.count("/"), n))
            used = set()
            visible = {}
            for name in order:
                cancel.check()
                parent = name.rpartition("/")[0]
                parent_vis = visible.get(parent, "")
                part = _encode_part(name.rsplit("/", 1)[-1])
                cand = f"{parent_vis}/{part}" if parent_vis else part
                vis = _unique(cand, used)
                visible[name] = vis
                member = members[name]
                if member.isdir() or member.isreg() or member.islnk():
                    if vis != name:
                        details[vis] = {"orig": name}
                else:
                    kind = _special_type(member)
                    item = {"orig": name, "type": kind,
                            "mode": member.mode, "uid": member.uid,
                            "gid": member.gid, "mtime": int(member.mtime)}
                    if kind == "symlink":
                        item["target"] = member.linkname
                    elif kind in ("chardev", "blockdev"):
                        item["major"] = member.devmajor
                        item["minor"] = member.devminor
                    else:
                        item["tar_type"] = member.type
                    details[vis] = item
            for name in order:
                cancel.check()
                member = members[name]
                vis = visible[name]
                target = files.joinpath(*vis.split("/"))
                target.parent.mkdir(parents=True, exist_ok=True)
                if member.isdir():
                    target.mkdir(exist_ok=True)
                elif member.isreg() or member.islnk():
                    data = _member_bytes(tar, members, member)
                    with target.open("xb") as out:
                        out.write(data)
                else:
                    target.write_text(_placeholder(member), encoding="utf-8")
        (stage / "解包说明.txt").write_text(README, encoding="utf-8")
        (stage / MANIFEST).write_text(
            json.dumps({"version": VERSION, "rootfs_sha256": digest_root(root),
                        "entries": details}, ensure_ascii=False, indent=2),
            encoding="utf-8")
        stage.rename(destination)
    special = sum(1 for vis, item in details.items() if item.get("type"))
    renamed = sum(1 for vis, item in details.items() if not item.get("type"))
    report(f"已完整解包 {len(visible)} 个条目；{special} 个符号链接/特殊条目用占位文件表示，"
           f"{renamed} 个条目因 Windows 命名限制改名。")
    return destination


def read_project(root, project):
    manifest = project / MANIFEST
    require(manifest.is_file(), f"请选择含有 {MANIFEST} 和 rootfs 的工作目录。")
    require(manifest.stat().st_size <= 64 * 1024**2, "工作目录描述文件过大。")
    details = json.loads(manifest.read_text(encoding="utf-8"))
    require(isinstance(details, dict) and details.get("version") == VERSION,
            "工作目录版本不受支持；请用本版本重新解包源固件。")
    require(details.get("rootfs_sha256") == digest_root(root),
            "工作目录与当前导入的源固件不匹配。")
    rootfs = project / "rootfs"
    require(rootfs.is_dir(), "工作目录中缺少 rootfs 文件夹。")
    return details, rootfs


def read_local(root):
    result = {}
    pending = [(root, "")]
    total = 0
    while pending:
        folder, prefix = pending.pop()
        for path in folder.iterdir():
            cancel.check()
            require(len(result) < MAX_FILES, f"目录条目过多：{path.name}")
            name = prefix + path.name
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode):
                result[name] = info
                pending.append((path, name + "/"))
            else:
                require(not (getattr(info, "st_file_attributes", 0) &
                             stat.FILE_ATTRIBUTE_REPARSE_POINT),
                        f"目录中存在 Windows 链接或特殊文件：{path}")
                result[name] = info
                total += info.st_size
                require(total <= MAX_BYTES, "编辑后的根文件系统解包大小超过 2 GiB。")
    return result


def rebuild_workspace(root, project, temp, report):
    details, files_root = read_project(root, project)
    mapping = details.get("entries", {})
    local = read_local(files_root)
    output = {}
    for vis, info in local.items():
        cancel.check()
        meta = mapping.get(vis, {})
        orig = meta.get("orig", vis)
        require(orig not in output, f"路径重复：{orig}")
        kind = meta.get("type")
        if kind:
            output[orig] = ("special", files_root / vis, meta, info)
        elif stat.S_ISDIR(info.st_mode):
            output[orig] = ("dir", files_root / vis, meta, info)
        else:
            output[orig] = ("file", files_root / vis, meta, info)

    with tarfile.open(source_archive(root, temp), "r:") as original, \
            tarfile.open(temp / "updated.tar", "w", format=tarfile.PAX_FORMAT) as updated:
        members = entries(original)
        require("." in members and members["."].isdir(), "源根文件系统缺少根目录属性。")
        expected = {}
        root_member = copy(members["."])
        updated.addfile(root_member)
        expected["."] = sq.signature(root_member, None)
        mtime = struct.unpack_from("<I", root, 8)[0]
        added = changed = skipped = 0
        for orig in sorted(output, key=lambda n: (n.count("/"), n)):
            cancel.check()
            kind, path, meta, info = output[orig]
            old = members.get(orig)
            if kind == "dir":
                member = copy(old) if old is not None and old.isdir() else tarfile.TarInfo("./" + orig)
                if old is None or not old.isdir():
                    added += 1
                    member.type = tarfile.DIRTYPE
                    member.mode = 0o755
                    member.mtime = mtime
                require(path.is_dir(), f"工作目录中缺少文件夹：{orig}")
                updated.addfile(member)
                expected[orig] = sq.signature(member, None)
                continue
            if kind == "file":
                member = copy(old) if old is not None and (old.isreg() or old.islnk()) \
                    else tarfile.TarInfo("./" + orig)
                if old is None or not (old.isreg() or old.islnk()):
                    added += 1
                    member.type = tarfile.REGTYPE
                    member.mode = (0o755 if orig.startswith(("bin/", "sbin/", "usr/bin/",
                                                             "usr/sbin/", "etc/init.d/",
                                                             "etc/uci-defaults/")) else 0o644)
                    member.mtime = mtime
                member.type = tarfile.REGTYPE
                member.linkname = ""
                member.size = info.st_size
                member.pax_headers = {k: v for k, v in member.pax_headers.items()
                                      if k not in ("size", "linkpath")}
                with path.open("rb") as stream:
                    reader = sq.HashingReader(stream)
                    updated.addfile(member, reader)
                digest = reader.hash.digest()
                if old is not None and old.isreg():
                    with original.extractfile(old) as stream:
                        changed += digest != hashlib.file_digest(stream, "sha256").digest()
                expected[orig] = sq.signature(member, digest)
                continue

            # special entry（占位文件被用户替换成真实文件时，按普通文件打包）
            if not path.is_file():
                continue
            data = _parse_placeholder(path)
            kind = data.get("type")
            if not kind:
                member = copy(old) if old is not None and (old.isreg() or old.islnk()) \
                    else tarfile.TarInfo("./" + orig)
                member.type = tarfile.REGTYPE
                member.linkname = ""
                member.size = info.st_size
                member.pax_headers = {k: v for k, v in member.pax_headers.items()
                                      if k not in ("size", "linkpath")}
                with path.open("rb") as stream:
                    reader = sq.HashingReader(stream)
                    updated.addfile(member, reader)
                expected[orig] = sq.signature(member, reader.hash.digest())
                continue
            member = copy(old) if old is not None else tarfile.TarInfo("./" + orig)
            if kind == "symlink":
                member.type = tarfile.SYMTYPE
                target = data.get("target", "").strip()
                require(target, f"符号链接占位文件缺少 target=：{path}")
                member.linkname = target
                member.size = 0
            elif kind in ("chardev", "blockdev"):
                member.type = tarfile.CHRTYPE if kind == "chardev" else tarfile.BLKTYPE
                try:
                    member.devmajor = int(data.get("major", "0"), 0)
                    member.devminor = int(data.get("minor", "0"), 0)
                except ValueError:
                    require(False, f"设备号格式不正确：{path}")
                member.linkname = ""
                member.size = 0
            elif kind == "fifo":
                member.type = tarfile.FIFOTYPE
                member.linkname = ""
                member.size = 0
            else:
                # 未知类型：保留原条目属性
                require(old is not None, f"无法还原未知类型条目：{orig}")
                member = copy(old)
            for key, attr, cast in (("mode", "mode", int), ("uid", "uid", int),
                                    ("gid", "gid", int), ("mtime", "mtime", float)):
                if key in data:
                    try:
                        setattr(member, attr, cast(data[key], 0) if cast is int else cast(data[key]))
                    except ValueError:
                        require(False, f"占位文件字段格式不正确：{key}={data[key]}")
            member.pax_headers = {k: v for k, v in member.pax_headers.items()
                                  if k not in ("size", "linkpath")}
            updated.addfile(member)
            expected[orig] = sq.signature(member, None)
        deleted = len(set(members) - set(output) - {"."})
        report(f"完整打包：新增/替换 {added}，内容修改 {changed}，删除 {deleted}。")
    return sq.pack_verified(root, temp, expected, report)
