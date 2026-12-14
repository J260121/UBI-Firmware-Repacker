"""Embed a UCI restore archive in a NAND TAR's SquashFS root."""
import hashlib
import io
import os
from pathlib import Path
import struct
import subprocess
import tarfile

import cancel
from ubi import require

ARCHIVE = "etc/.ubi-repacker-config.tar.gz"
HOOK = "etc/uci-defaults/zzzz-ubi-repacker-restore"
PREVIEW = "etc/.ubi-repacker-preview.json"
MEMBERS = (ARCHIVE, HOOK, PREVIEW)
MARKER = b"# UBI-Firmware-Repacker 1.2\n"
SCRIPT = b"""#!/bin/sh
archive=/rom/etc/.ubi-repacker-config.tar.gz
[ -r "$archive" ] || exit 1
[ -d /etc/config ] || exit 1
uci -q commit || exit 1
tar -xzf "$archive" -C / || exit 1
exit 0
"""
TOOLS = Path(__file__).with_name("sqfs-tools")
COMPRESSORS = {1:"gzip", 2:"lzma", 3:"lzo", 4:"xz", 5:"lz4", 6:"zstd"}


def signature(member, digest):
    xattrs = tuple(sorted((k,v) for k,v in member.pax_headers.items()
                          if k.startswith(("SCHILY.xattr.", "LIBARCHIVE.xattr."))))
    link = member.linkname.removeprefix("./") if member.islnk() else member.linkname
    return (member.type, member.mode, member.uid, member.gid, int(member.mtime),
            member.size, link, member.devmajor, member.devminor, xattrs, digest)


class HashingReader:
    def __init__(self, file):
        self.file = file
        self.hash = hashlib.sha256()

    def read(self, size=-1):
        value = self.file.read(size)
        self.hash.update(value)
        return value


def call(command, arguments, temp, *, stdin=None, stdout=None):
    exe = TOOLS / (command + ".exe" if os.name == "nt" else command)
    require(exe.is_file(), "缺少内置 SquashFS 工具，请重新下载此程序。")
    cancel.check()
    try:
        returncode, _, stderr = cancel.run(
            [str(exe), *arguments], cwd=temp, stdin=stdin,
            stdout=stdout if stdout is not None else subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except cancel.Cancelled:
        raise
    error = stderr.decode("utf-8", "replace").strip()
    require(returncode == 0, f"{command} 处理失败（{returncode}）：{error[:400]}")


def unpack(temp, image, tar):
    with (temp / tar).open("wb") as output:
        call("sqfs2tar", ["--no-skip", "--root-becomes", ".", image], temp, stdout=output)


def rebuild(root, files, temp, report, *, remove=(), clear_custom=True):
    original = temp / "original.sqfs"
    original.write_bytes(root)
    mtime = struct.unpack_from("<I", root, 8)[0]

    report("正在读取 SquashFS 文件和 Linux 元数据…")
    unpack(temp, original.name, "source.tar")
    expected = {}
    with tarfile.open(temp / "source.tar", "r:") as source, \
            tarfile.open(temp / "updated.tar", "w", format=tarfile.PAX_FORMAT) as updated:
        for member in source:
            cancel.check()
            name = member.name.removeprefix("./")
            if name in remove or name in files or clear_custom and (
                    name in MEMBERS or name == "etc/.ubi-repacker-hooks" or name.startswith("etc/.ubi-repacker-hooks/")):
                continue
            require(name not in expected, "SquashFS 文件路径重复。")
            reader = HashingReader(source.extractfile(member)) if member.isfile() else None
            updated.addfile(member, reader)
            expected[name] = signature(member, reader.hash.digest() if reader else None)
        for filename, (payload, mode) in files.items():
            member = tarfile.TarInfo("./" + filename)
            member.mode, member.mtime, member.size = mode, mtime, len(payload)
            updated.addfile(member, io.BytesIO(payload))
            expected[filename] = signature(member, hashlib.sha256(payload).digest())
    (temp / "source.tar").unlink()
    return pack_verified(root,temp,expected,report)


def pack_verified(root,temp,expected,report):
    mtime, block_size = struct.unpack_from("<II", root, 8)
    method, _, flags = struct.unpack_from("<HHH", root, 20)
    require(method in COMPRESSORS and block_size in (4096,8192,16384,32768,65536,131072,262144,524288,1048576),
            "未知的 SquashFS 压缩参数。")
    report("正在压缩固件根文件系统…")
    args = ["--no-skip", "--no-pad", "--quiet", "-c", COMPRESSORS[method],
            "-b", str(block_size), "-d", f"mtime={mtime}", "-j", "4"]
    if flags & 0x80:
        args.append("--exportable")
    if not flags & 0x20:
        args.append("--no-tail-packing")
    with (temp / "updated.tar").open("rb") as source:
        call("tar2sqfs", [*args, "rebuilt.sqfs"], temp, stdin=source)
    (temp / "updated.tar").unlink()

    report("正在复验重打包后的文件内容和元数据…")
    unpack(temp, "rebuilt.sqfs", "verified.tar")
    with tarfile.open(temp / "verified.tar", "r:") as verified:
        for member in verified:
            cancel.check()
            name = member.name.removeprefix("./")
            digest = hashlib.file_digest(verified.extractfile(member), "sha256").digest() if member.isfile() else None
            require(expected.pop(name, None) == signature(member, digest),
                    f"SquashFS 复验失败，文件内容或元数据发生变化：{name}。")
    require(not expected, "SquashFS 复验失败，重打包后有文件缺失。")
    return (temp / "rebuilt.sqfs").read_bytes()
