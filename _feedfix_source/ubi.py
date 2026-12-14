"""UBI container reader and compact factory image writer."""
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from math import ceil
import mmap
import secrets
import struct
import zlib

EC = b"UBI#"
VID = b"UBI!"
LAYOUT = 0x7fffefff
VTBL_SIZE = 172
VTBL_COUNT = 128
FF = b"\xff"


class FirmwareError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise FirmwareError(message)


def crc(data):
    return zlib.crc32(data) ^ 0xffffffff


def be32(data, at):
    return struct.unpack_from(">I", data, at)[0]


def header_ok(data, magic):
    return len(data) == 64 and data[:4] == magic and data[4] == 1 and crc(data[:60]) == be32(data, 60)


@dataclass(frozen=True)
class Geometry:
    peb: int
    vid: int
    data: int
    start: int
    page: int = 0
    spare: int = 0
    spare_mode: str = ""

    @property
    def stride(self):
        return self.peb + (self.peb // self.page * self.spare if self.page else 0)

    @property
    def leb(self):
        return self.peb - self.data

    def block(self, source, offset):
        if self.spare_mode == "qcom":
            return b"".join(
                source[page+word:page+word+464] + source[page+word+465:page+word+end]
                for page in range(offset, offset+self.stride, 2112)
                for word, end in ((0,517),(528,517),(1056,517),(1584,501))
            )
        if self.spare_mode == "pages":
            stride = self.page + self.spare
            return b"".join(source[i:i + self.page] for i in range(offset, offset + self.stride, stride))
        return source[offset:offset + self.peb]


@dataclass(frozen=True)
class Mapping:
    offset: int
    seq: int
    size: int
    used: int
    typ: int
    pad: int


@dataclass(frozen=True)
class Volume:
    ident: int
    name: str
    reserved: int
    alignment: int
    pad: int
    typ: int
    flags: int
    entries: dict

    @property
    def high(self):
        return max(self.entries, default=-1) + 1


def geometry_at(raw, start, ec):
    vid, data, _ = struct.unpack_from(">III", ec, 16)
    if not (64 <= vid < data <= 32768):
        return None
    candidates = []
    for peb in (65536, 131072, 262144, 524288, 1048576):
        formats = [(0, 0, "")]
        formats += [(page, spare, mode) for page, spares in ((2048,(64,128)),(4096,(128,224,256)),(8192,(448,640)))
                    if peb % page == 0 for spare in spares for mode in ("pages", "tail")]
        formats.append((2048, 64, "qcom"))
        for page, spare, mode in formats:
            geometry = Geometry(peb, vid, data, start, page, spare, mode)
            if start % geometry.stride or start + 2 * geometry.stride > len(raw):
                continue
            first = geometry.block(raw, start)
            if not header_ok(first[vid:vid+64], VID):
                continue
            table = first[data:data+VTBL_SIZE*VTBL_COUNT]
            table_valid = len(table)==VTBL_SIZE*VTBL_COUNT and all(
                crc(table[i:i+168]) == be32(table,i+168) for i in range(0,len(table),172)
            )
            matches = sum(
                header_ok(raw[start+i*geometry.stride:start+i*geometry.stride+64], EC)
                for i in range(1, 9) if start + i*geometry.stride + 64 <= len(raw)
            )
            if matches:
                candidates.append((table_valid, matches, -peb, mode != "tail", geometry))
    if not candidates:
        return None
    best = max(candidates, key=lambda item: item[:4])
    return best[4]


class UbiImage:
    def __init__(self, filename):
        self.file = open(filename, "rb")
        try:
            require(self.file.seek(0, 2) >= 131072, "文件太小，无法识别为 UBI。")
            self.raw = mmap.mmap(self.file.fileno(), 0, access=mmap.ACCESS_READ)
            self.geometry = self._locate()
            self.volumes, self.block_count, self.notices = self._scan()
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        if getattr(self, "raw", None) is not None:
            self.raw.close()
            self.raw = None
        self.file.close()

    def _locate(self):
        candidates = []
        offset = 0
        while (offset := self.raw.find(EC, offset)) != -1:
            ec = self.raw[offset:offset+64]
            if offset % 512 == 0 and header_ok(ec, EC):
                geometry = geometry_at(self.raw, offset, ec)
                if geometry is not None:
                    block = geometry.block(self.raw, offset)
                    header = block[geometry.vid:geometry.vid+64]
                    if be32(header, 8) == LAYOUT:
                        candidates.append(geometry)
                        if be32(header, 12) == 0:
                            return self._region_start(geometry, ec)
            offset += 4
        if candidates:
            geometry = candidates[0]
            return self._region_start(geometry, self.raw[geometry.start:geometry.start+64])
        raise FirmwareError("没有找到有效 UBI 卷表。请导入 UBI 分区备份、受支持的编程器 BIN 或升级包。")

    def _region_start(self, geometry, ec):
        first = geometry.start
        for previous in range(first-geometry.stride, -1, -geometry.stride):
            header = self.raw[previous:previous+64]
            if not header_ok(header,EC) or header[16:28] != ec[16:28]:
                break
            first = previous
        return replace(geometry,start=first)

    def _scan(self):
        g = self.geometry
        mappings = defaultdict(dict)
        notices = Counter()
        tables = {}
        sequence = None
        started = 0
        count = 0
        for offset in range(g.start, len(self.raw) - g.stride + 1, g.stride):
            ec = self.raw[offset:offset+64]
            if not header_ok(ec, EC):
                if not self.raw[offset:offset+g.stride].strip(FF):
                    count += 1
                    continue
                if g.start and started and ec[:4] != EC:
                    break
                notices["无效 EC 头"] += 1
                continue
            vid_offset, data_offset, current_seq = struct.unpack_from(">III", ec, 16)
            if sequence is None:
                sequence = current_seq
            if (vid_offset, data_offset) != (g.vid, g.data) or (sequence and current_seq and current_seq != sequence):
                notices["发现后续 UBI 区域，已按第一个区域导入"] += 1
                break
            count += 1
            started += 1
            block = g.block(self.raw, offset)
            header = block[g.vid:g.vid+64]
            if header == FF * 64:
                continue
            if not header_ok(header, VID):
                notices["无效 VID 头"] += 1
                continue
            typ, copy = header[5:7]
            ident, logical, _, size, used, pad, checksum = struct.unpack_from(">7I", header, 8)
            sq = struct.unpack_from(">Q", header, 40)[0]
            if typ not in (1, 2) or pad >= g.leb or size > g.leb - pad:
                notices["无效 VID 内容"] += 1
                continue
            if (typ == 2 or copy) and crc(block[g.data:g.data+size]) != checksum:
                notices["卷数据 CRC 错误"] += 1
                continue
            if ident == LAYOUT:
                table = block[g.data:g.data+VTBL_SIZE*VTBL_COUNT]
                if all(crc(table[i:i+168]) == be32(table, i+168) for i in range(0,len(table),172)):
                    if logical not in tables or tables[logical][0] < sq:
                        tables[logical] = (sq, table)
                continue
            old = mappings[ident].get(logical)
            if old and old.seq >= sq:
                continue
            mappings[ident][logical] = Mapping(offset, sq, size, used, typ, pad)
        require(tables, "UBI 卷表副本的 CRC 校验失败。编程器备份可能需要 ECC 纠错。")
        require(len({t for _,t in tables.values()}) == 1, "两份有效 UBI 卷表不一致，请使用干净的备份。")
        if set(tables) != {0,1}:
            notices["仅一份有效卷表"] += 1
        table = next(iter(tables.values()))[1]
        volumes = {}
        for ident in range(VTBL_COUNT):
            record = table[ident*172:ident*172+172]
            reserved, align, pad, typ, update, nlen = struct.unpack_from(">IIIBBH", record)
            if not reserved:
                continue
            require(not update and 0<nlen<=127 and align>0 and pad<g.leb and typ in (1,2),
                    "卷表记录异常，或卷正在更新。")
            name = record[16:16+nlen].decode("ascii", "strict")
            require(name and all(x.isalnum() or x in "_-." for x in name) and name not in (".",".."),
                    "UBI 卷名称无法安全导出。")
            entries = mappings.pop(ident, {})
            require(all(n<reserved and b.typ==typ and b.pad==pad for n,b in entries.items()),
                    "卷映射与卷表不一致。")
            require(name not in volumes, "卷名称重复。")
            volumes[name] = Volume(ident,name,reserved,align,pad,typ,record[144],entries)
        require(not mappings and volumes, "存在卷表之外的卷，或卷表为空。")
        self.sequence = sequence
        return volumes, count, notices

    def payload(self, volume, logical):
        g = self.geometry
        width = g.leb - volume.pad
        mapping = volume.entries.get(logical)
        if mapping is None:
            return FF * width
        raw = g.block(self.raw, mapping.offset)
        return raw[g.data:g.data + (mapping.size if volume.typ == 2 else width)]

    def read_volume(self, name, limit=None, dense=False):
        volume = self.volumes[name]
        width = self.geometry.leb - volume.pad
        needed = volume.high if limit is None else min(volume.high, ceil(limit / width))
        require(not dense or set(range(needed)).issubset(volume.entries), f"{name} 有缺失 LEB。")
        value = b"".join(self.payload(volume, i) for i in range(needed))
        return value if limit is None else value[:limit]

    def write_volume(self, name, out):
        volume = self.volumes[name]
        for logical in range(volume.high):
            out.write(self.payload(volume,logical))


def make_header(magic, values):
    header = bytearray(64)
    header[:4] = magic
    header[4] = 1
    for fmt, offset, args in values:
        struct.pack_into(fmt, header, offset, *args)
    struct.pack_into(">I",header,60,crc(header[:60]))
    return header


def factory_image(out, source, include_data, *, root=None, available_pebs=None):
    g = source.geometry
    names = ("kernel","rootfs","rootfs_data")
    require(set(source.volumes) == set(names), "此 factory 模式需要 kernel、rootfs、rootfs_data 三卷。")
    volumes = [source.volumes[n] for n in names]
    require([v.ident for v in volumes] == [0,1,2] and all(v.typ==1 and v.pad==0 and v.alignment==1 for v in volumes),
            "AX6 factory 需要 kernel、rootfs、rootfs_data 严格依次排列的动态卷。")
    require((g.peb,g.vid,g.data)==(131072,2048,4096), "AX6 样本使用 128 KiB PEB 与 2 KiB VID 偏移。")
    require(all(v.entries and v.high==len(v.entries) for v in volumes[:2]), "kernel 或 rootfs 映射不连续。")
    payloads = [sorted(v.entries) for v in volumes]
    if not include_data:
        payloads[2] = []
    if root is not None:
        count=(len(root)+g.leb-1)//g.leb
        overlay_reserve=volumes[2].reserved if include_data else 9
        available=volumes[1].reserved+max(0,volumes[2].reserved-overlay_reserve)
        if available_pebs is not None:
            available=available_pebs-volumes[0].high-overlay_reserve
        require(count<=available,f"新 rootfs 需要 {count} 个 LEB，上限为 {available} 个。请缩减修改后的文件。")
        payloads[1]=range(count)
    reserved = [len(payloads[0]),len(payloads[1]),volumes[2].reserved if include_data else 9]
    seq = secrets.randbelow(0x7ffffffe)+1
    ec = make_header(EC,[(">III",16,(g.vid,g.data,seq))])
    table = bytearray()
    for ident in range(VTBL_COUNT):
        record = bytearray(172)
        if ident<3:
            name=names[ident].encode()
            struct.pack_into(">IIIBBH",record,0,reserved[ident],1,0,1,0,len(name))
            record[16:16+len(name)] = name
            record[144] = int(ident==2 and not include_data)
        struct.pack_into(">I",record,168,crc(record[:168]))
        table.extend(record)

    def emit(ident, logical, data):
        vid = make_header(VID,[(">BBBII",5,(1,0,5 if ident==LAYOUT else 0,ident,logical))])
        block = bytearray(FF*g.peb)
        block[:64] = ec
        block[g.vid:g.vid+64] = vid
        block[g.data:g.data+len(data)] = data
        out.write(block)

    emit(LAYOUT,0,table)
    emit(LAYOUT,1,table)
    for volume, mapped in zip(volumes,payloads):
        for logical in mapped:
            data=root[logical*g.leb:(logical+1)*g.leb] if volume.name=="rootfs" and root is not None else source.payload(volume,logical)
            emit(volume.ident,logical,data)
