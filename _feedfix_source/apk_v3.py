"""Minimal APK v3 (ADB container) reader for the repacker.

Reads package metadata and extracts the file tree (contents, symlinks,
directories) without requiring apk-tools.  Only the unencrypted package
format is handled; signatures are ignored.
"""
import hashlib
import base64
import struct
import zlib
from pathlib import Path

T_INT = 0x10000000
T_INT32 = 0x20000000
T_INT64 = 0x30000000
T_BLOB8 = 0x80000000
T_BLOB16 = 0x90000000
T_BLOB32 = 0xA0000000
T_ARRAY = 0xD0000000
T_OBJECT = 0xE0000000

S_IFMT = 0o170000
S_IFLNK = 0o120000
S_IFCHR = 0o020000
S_IFBLK = 0o060000
S_IFIFO = 0o010000


class ApkError(ValueError):
    pass


class _Adb:
    def __init__(self, blob):
        self.b = blob

    def u32(self, off):
        return struct.unpack_from("<I", self.b, off)[0]

    def u16(self, off):
        return struct.unpack_from("<H", self.b, off)[0]

    def blob(self, value):
        kind = value & 0xF0000000
        off = value & 0x0FFFFFFF
        if kind == T_BLOB8:
            size, start = self.b[off], off + 1
        elif kind == T_BLOB16:
            size, start = self.u16(off), off + 2
        elif kind == T_BLOB32:
            size, start = self.u32(off), off + 4
        else:
            return b""
        return self.b[start:start + size]

    def integer(self, value):
        kind = value & 0xF0000000
        if kind == T_INT:
            return value & 0x0FFFFFFF
        if kind == T_INT32:
            return self.u32(value & 0x0FFFFFFF)
        if kind == T_INT64:
            return struct.unpack_from("<Q", self.b, value & 0x0FFFFFFF)[0]
        return 0

    def obj(self, value):
        off = value & 0x0FFFFFFF
        count = self.u32(off)
        if not 0 < count <= 0x1000000:
            return []
        return [self.u32(off + 4 * i) for i in range(count)]


def _decompress(data):
    if data[:4] == b"ADBd":
        raw = zlib.decompress(data[4:], -15)
    elif data[:4] == b"ADB.":
        raw = data
    elif data[:4] == b"ADBc":
        alg = data[4]
        body = data[6:]
        if alg == 1:
            raw = b"ADB." + zlib.decompress(body, -15)
        elif alg == 2:
            try:
                import zstandard
            except Exception as error:
                raise ApkError(f"APK 使用 zstd 压缩，但缺少 zstd 支持：{error}")
            dctx = zstandard.ZstdDecompressor()
            raw = b"ADB." + dctx.decompress(body, max_output_size=256 * 1024 * 1024)
        else:
            raise ApkError(f"未知 APK 压缩算法：{alg}")
    else:
        raise ApkError(f"不是 APK v3 文件（magic={data[:4]!r}）")
    if raw[:4] != b"ADB.":
        raise ApkError("APK 内部 ADB 头无效")
    return raw


def _parse_blocks(raw):
    data = raw[8:]
    blocks = []
    pos = 0
    while pos + 4 <= len(data):
        type_size = struct.unpack_from("<I", data, pos)[0]
        kind = type_size >> 30
        rawsize = type_size & 0x3FFFFFFF
        hdr = 4
        if kind == 3:
            if pos + 16 > len(data):
                break
            rawsize = struct.unpack_from("<Q", data, pos + 8)[0]
            hdr = 16
        size = (rawsize + 7) & ~7
        blocks.append((kind, data[pos + hdr:pos + rawsize]))
        pos += size
    return blocks


def _blob_or_int(db, value):
    kind = value & 0xF0000000
    if kind in (T_BLOB8, T_BLOB16, T_BLOB32):
        return db.blob(value)
    return db.integer(value)


def read_package(path):
    """Return ``(meta, entries)`` for an APK v3 package.

    ``entries`` is an ordered list of dicts with ``path`` (relative, no
    leading slash), ``kind`` (dir/file/symlink/chardev/blockdev/fifo),
    ``mode``, ``uid``, ``gid``, ``mtime``, ``data`` and/or ``target``.
    """
    data = Path(path).read_bytes()
    raw = _decompress(data)
    blocks = _parse_blocks(raw)
    adb_blob = next((payload for kind, payload in blocks if kind == 0), None)
    if adb_blob is None:
        raise ApkError("APK 缺少 ADB 数据块")
    datas = [payload for kind, payload in blocks if kind == 2]
    db = _Adb(adb_blob)
    _, version, _, root = struct.unpack_from("<BBHI", adb_blob, 0)
    if version not in (0, 1, 2):
        raise ApkError(f"不支持的 ADB 版本：{version}")
    rootobj = db.obj(root)
    if len(rootobj) < 3:
        raise ApkError("APK 根对象缺少包信息")

    def pkg_field(index):
        return rootobj[index] if index < len(rootobj) else 0

    pkg = db.obj(pkg_field(1))
    meta = {"name": "", "version": "", "arch": "", "description": "",
            "license": "", "origin": "", "maintainer": "", "url": "",
            "installed_size": 0, "file_size": 0, "depends": [], "provides": [],
            "checksum": "Q1" + base64.b64encode(
                hashlib.sha256(adb_blob).digest()[:20]).decode()}
    for index, key in ((1, "name"), (2, "version"), (4, "description"),
                       (5, "arch"), (6, "license"), (7, "origin"),
                       (8, "maintainer"), (9, "url")):
        if index < len(pkg):
            value = _blob_or_int(db, pkg[index])
            if isinstance(value, bytes):
                value = value.decode("utf-8", "replace")
            meta[key] = value
    if len(pkg) > 12:
        meta["installed_size"] = db.integer(pkg[12])
    if len(pkg) > 13:
        meta["file_size"] = db.integer(pkg[13])

    paths = db.obj(pkg_field(2))
    entries = []
    data_index = 0
    path_index = 0
    for p in range(1, len(paths)):
        path = db.obj(paths[p])
        path_index += 1
        dirname = db.blob(path[1]).decode("utf-8", "replace") if len(path) > 1 else ""
        acl = db.obj(path[2]) if len(path) > 2 else []
        mode = db.integer(acl[1]) if len(acl) > 1 else 0o755
        uid = 0
        gid = 0
        mtime = 0
        if dirname:
            entries.append({"path": dirname.strip("/"), "kind": "dir",
                            "mode": mode, "uid": uid, "gid": gid, "mtime": mtime})
        files = db.obj(path[3]) if len(path) > 3 else []
        for f in range(1, len(files)):
            file_index = f
            fi = db.obj(files[f])
            fname = db.blob(fi[1]).decode("utf-8", "replace") if len(fi) > 1 else ""
            facl = db.obj(fi[2]) if len(fi) > 2 else []
            size = db.integer(fi[3]) if len(fi) > 3 else 0
            mtime = db.integer(fi[4]) if len(fi) > 4 else 0
            hashes = db.blob(fi[5]) if len(fi) > 5 else b""
            target = db.blob(fi[6]) if len(fi) > 6 else b""
            fmode = db.integer(facl[1]) if len(facl) > 1 else 0o644
            rel = (dirname.strip("/") + "/" + fname).strip("/") if dirname else fname
            entry = {"path": rel, "mode": fmode, "uid": uid, "gid": gid,
                     "mtime": mtime, "data": None, "target": None, "kind": "file"}
            if target:
                raw_mode = struct.unpack_from("<H", target, 0)[0]
                payload = target[2:]
                kind_bits = raw_mode & S_IFMT
                if kind_bits == S_IFLNK:
                    entry["kind"] = "symlink"
                    entry["target"] = payload.decode("utf-8", "replace")
                    entry["data"] = payload
                elif kind_bits in (S_IFCHR, S_IFBLK, S_IFIFO):
                    entry["kind"] = {S_IFCHR: "chardev", S_IFBLK: "blockdev",
                                     S_IFIFO: "fifo"}[kind_bits]
                    entry["data"] = payload
                else:
                    entry["kind"] = "file"
                    entry["target"] = payload.decode("utf-8", "replace")
                    entry["data"] = payload
            elif size > 0:
                if data_index >= len(datas):
                    raise ApkError(f"APK 数据块不足，缺少 {rel}")
                block = datas[data_index]
                data_index += 1
                if len(block) < 8:
                    raise ApkError(f"APK 数据块头损坏：{rel}")
                block_path, block_file = struct.unpack_from("<II", block, 0)
                if block_path != path_index or block_file != file_index:
                    raise ApkError(f"APK 数据块顺序异常：{rel}")
                content = block[8:]
                if len(content) != size:
                    raise ApkError(f"APK 文件长度不符：{rel}")
                if hashes and hashlib.sha256(content).digest() != hashes:
                    raise ApkError(f"APK 文件校验失败：{rel}")
                entry["data"] = content
            entries.append(entry)
    return meta, entries
