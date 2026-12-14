"""Firmware identification, validation and export rules."""
from contextlib import contextmanager
from dataclasses import dataclass, replace
import gzip
import hashlib
import io
import json
import lzma
import mmap
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import struct
import tarfile
import tempfile
import zipfile
import zlib

from PySquashfsImage import SquashFsImage
from ubireader.ubi_io import ubi_file
from ubireader.ubifs import ubifs, walk
from ubireader.ubifs.misc import process_reg_file

from ubi import FirmwareError, UbiImage, be32, crc, factory_image, require
import squashfs_config as squashcfg
from gpt import parse_gpt
from customize import Options, root_hash, hook, preview_settings

FIT = b"\xd0\x0d\xfe\xed"
UBIFS = b"\x31\x18\x10\x06"
MAX_ROOT = 450 * 1024**2
MAX_ARCHIVE = 2 * 1024**3
AX6 = "redmi,ax6"
AX6_STOCK = "redmi,ax6-stock"
AX6_STOCK_SLOT = 0x23C0000
N60 = "netcore,n60-pro"
KNOWN_MTK = {0x07280000:"netcore_n60-pro",0x1cc00000:"netcore_n60-pro512",0x1ea00000:"netcore_n60-pro"}
CONFIG_LIMIT = 32 * 1024**2


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fdt(data):
    require(len(data) >= 40, "FIT 或设备树头不完整。")
    magic, total, start, strings, _, version, _, _, slen, nlen = struct.unpack_from(">10I", data)
    require(magic==0xd00dfeed and 40<=total<=len(data) and version>=17
            and 40<=start<start+nlen<=total and 40<=strings<=strings+slen<=total, "FIT 或设备树头异常。")
    nodes = {}
    stack = []
    i = start
    while i+4 <= start+nlen:
        token = be32(data,i)
        i+=4
        if token==1:
            end = data.find(b"\0",i,start+nlen)
            require(end>=i, "设备树节点名不完整。")
            stack.append(data[i:end].decode("ascii"))
            i=(end+4)&~3
            key="/".join(stack) or "/"
            require(key not in nodes and len(stack)<=100, "设备树结构异常。")
            nodes[key]={}
        elif token==2:
            require(stack, "设备树节点闭合异常。")
            stack.pop()
        elif token==3:
            require(stack and i+8<=start+nlen, "设备树属性头异常。")
            size, name = struct.unpack_from(">II",data,i)
            i+=8
            end=data.find(b"\0",strings+name,strings+slen)
            require(end>=strings+name and i+size<=start+nlen, "设备树属性长度异常。")
            name=data[strings+name:end].decode("ascii")
            nodes["/".join(stack) or "/"][name]=data[i:i+size]
            i=(i+size+3)&~3
        elif token==9:
            require(not stack and "/" in nodes, "设备树结束位置异常。")
            return total,nodes
        else:
            require(token==4, "设备树节点类型异常。")
    raise FirmwareError("设备树没有完整结束标记。")


def strings(data):
    return [part.decode("utf-8", "replace") for part in data.rstrip(b"\0").split(b"\0")]


def fit_images(data,total,nodes):
    info={}
    end=total
    for node, props in nodes.items():
        if not re.fullmatch(r"/images/[^/]+",node):
            continue
        offset = None
        locations={"data","data-offset","data-position"} & props.keys()
        require(len(locations)==1,"FIT 镜像数据位置缺失或冲突。")
        for key in locations-{"data"}:
            require(len(props[key])==4 and len(props.get("data-size",b""))==4,"FIT 外置数据字段长度异常。")
        if "data-position" in props:
            offset=be32(props["data-position"],0)
        elif "data-offset" in props:
            offset=((total+3)&~3)+be32(props["data-offset"],0)
        if offset is not None:
            count=be32(props["data-size"],0)
            require(total<=offset<offset+count<=len(data), "FIT 外部数据超出镜像。")
            value=data[offset:offset+count]
            end=max(end,offset+count)
        else:
            value=props.get("data",b"")
        require(value,"FIT 镜像数据为空。")
        hashes=0
        for name,h in nodes.items():
            if not name.startswith(node+"/hash") or "algo" not in h:
                continue
            algo=strings(h["algo"])[0]
            if algo=="crc32":
                actual=struct.pack(">I",zlib.crc32(value))
            elif algo in ("sha1","sha256","sha384","sha512"):
                actual=hashlib.new(algo,value).digest()
            else:
                continue
            require(actual==h.get("value"),f"FIT 哈希错误：{node} ({algo})。")
            hashes+=1
        require(hashes,f"FIT 镜像缺少可校验的哈希：{node}。")
        info[node.rsplit("/",1)[1]]=(props,value)
    return info,end


def check_fit(data):
    total,nodes=fdt(data)
    info,end=fit_images(data,total,nodes)
    config=strings(nodes.get("/configurations",{}).get("default",b""))[0]
    choices=nodes.get("/configurations/"+config,{})
    kernel=strings(choices.get("kernel",b""))[0]
    dtb=strings(choices.get("fdt",b""))[0]
    require(kernel in info and dtb in info,"FIT 默认配置缺少内核或设备树。")
    props,raw=info[dtb]
    compression=strings(props.get("compression",b"none"))[0]
    if compression=="gzip":
        raw=gzip.decompress(raw)
    elif compression=="lzma":
        raw=lzma.decompress(raw)
    else:
        require(compression=="none","无法解码 FIT 的设备树压缩方式。")
    _,dt=fdt(raw)
    root=dt["/"]
    model=strings(root.get("model",b""))[0]
    compatible=strings(root.get("compatible",b""))
    partitions=[(name,be32(p["reg"],0),be32(p["reg"],4)) for name,p in dt.items()
                if p.get("label")==b"ubi\0" and len(p.get("reg",b""))==8]
    embedded=[value for _,value in info.values() if value[:4]==b"hsqs"]
    require(len(embedded)<=1,"FIT 中含多个根文件系统。")
    return model,compatible,partitions,end,embedded[0] if embedded else None


def check_root(data, report):
    require(len(data)>=96 and data[:4]==b"hsqs","未找到 SquashFS 根文件系统。")
    size=struct.unpack_from("<Q",data,40)[0]
    require(96<=size<=len(data)<=MAX_ROOT, "SquashFS 大小异常。")
    require(not data[size:].strip(b"\x00\xff"),"SquashFS 末尾有其他内容，无法安全重打包。")
    report("解压检查 SquashFS 文件…")
    root=data[:size]
    with SquashFsImage.from_bytes(root) as image:
        release=image.select("/etc/openwrt_release")
        release_text=release.read_text(errors="replace") if release and release.is_file else ""
        release_info={}
        for line in release_text.splitlines():
            key,sep,value=line.partition("=")
            if sep and key.startswith("DISTRIB_"):
                release_info[key]=value.strip("'\"")
        os_release=image.select("/etc/os-release")
        if os_release and os_release.is_file:
            for line in os_release.read_text(errors="replace").splitlines():
                key,sep,value=line.partition("=")
                if not sep:
                    continue
                key=key.strip(); value=value.strip().strip("'\"")
                if key=="ID" and not release_info.get("DISTRIB_ID"):
                    release_info["DISTRIB_ID"]=value
                elif key=="VERSION_ID" and not release_info.get("DISTRIB_RELEASE"):
                    release_info["DISTRIB_RELEASE"]=value
                elif key=="PRETTY_NAME" and not release_info.get("DISTRIB_DESCRIPTION"):
                    release_info["DISTRIB_DESCRIPTION"]=value
        count=0
        for node in image:
            if node.is_file:
                require(len(node.read_bytes())==node.size,"SquashFS 文件解压长度异常。")
                count+=1
    report(f"已逐个读取 SquashFS 中的 {count} 个普通文件。")
    return size,release_info


def metadata_tail(data, signature=None):
    stop=len(data)
    meta=None
    while stop>=16 and data[stop-16:stop-12]==b"FWx0":
        _, checksum, typ, size=struct.unpack_from(">4sIB3xI",data,stop-16)
        start=stop-size
        require(0<=start<=stop-16 and crc(data[:stop-16])==checksum,"fwtool 元数据 CRC 校验失败。")
        if typ==1:
            require(meta is None and data[start:start+8]==b"\0"*8,"fwtool 元数据版本异常。")
            meta=json.loads(data[start+8:stop-16])
        elif typ==0:
            if signature is not None:
                signature.append(True)
        else:
            raise FirmwareError("未知 fwtool 尾部记录。")
        stop=start
    return stop,meta


@contextmanager
def open_upgrade_tar(path, signatures=None):
    require(path.stat().st_size<=MAX_ROOT+32*1024**2,"升级包超出支持大小。")
    data=path.read_bytes()
    end,meta=metadata_tail(data,signatures)
    with tarfile.open(fileobj=io.BytesIO(memoryview(data)[:end]),mode="r:") as tar:
        items=tar.getmembers()
        directories=[m.name.rstrip("/") for m in items if m.isdir()]
        require(len(directories)==1 and directories[0].startswith("sysupgrade-"),"升级包目录异常。")
        base=directories[0]
        names={m.name:m for m in items if m.isfile()}
        allowed={base+"/"+n for n in ("kernel","root","CONTROL","config-backup.tar.gz")}
        require(len(names)==len(items)-1 and set(names).issubset(allowed)
                and all(base+"/"+k in names for k in ("kernel","root","CONTROL")),"升级包成员与已知格式不符。")
        def read(member, limit):
            entry=names[base+"/"+member]
            require(0<entry.size<=limit, f"{member} 长度异常。")
            return tar.extractfile(entry).read()
        board=base.removeprefix("sysupgrade-")
        require(re.fullmatch(r"[A-Za-z0-9_,.+-]+",board),"升级包设备目录名异常。")
        require(meta is None or isinstance(meta,dict),"fwtool 设备元数据格式异常。")
        control=read("CONTROL",4096).strip()
        want=("BOARD="+board).encode()
        if control != want:
            text=control.decode("ascii","replace").strip()
            value=text.removeprefix("BOARD=")
            require(text.startswith("BOARD=") and value.replace(",","_")==board.replace(",","_"),
                    "CONTROL 的设备标识与目录不一致。")
        yield tar, base, read, meta, board, base+"/config-backup.tar.gz" not in names


def existing_tar(path, signatures=None):
    with open_upgrade_tar(path,signatures) as (_,_,read,meta,board,unchanged):
        return read("kernel",32*1024**2),read("root",MAX_ROOT),meta,board,unchanged


@contextmanager
def input_file(path):
    with path.open("rb") as file:
        zipped=file.read(4)==b"PK\x03\x04"
    if not zipped:
        yield path
        return
    with tempfile.TemporaryDirectory(prefix="ubibuilder-") as folder, zipfile.ZipFile(path) as archive:
        images=[m for m in archive.infolist() if not m.is_dir() and m.filename.lower().endswith((".bin",".ubi",".img",".itb",".tar"))]
        if len(images)>1:
            images=[m for m in images if PurePosixPath(m.filename).stem.casefold()==path.stem.casefold()]
        require(len(images)==1 and 0<images[0].file_size<=MAX_ARCHIVE,"ZIP 需要包含一个不超过 2 GiB 的固件 BIN、UBI、IMG、ITB 或 TAR。")
        output=Path(folder)/"image.bin"
        with archive.open(images[0]) as src,output.open("wb") as out:
            shutil.copyfileobj(src,out,1024**2)
        yield output


@dataclass
class Image:
    platform: str
    model: str
    profile: str
    board: str
    capacity: int
    release: dict
    kernel: bytes
    root: bytes
    ubi: object
    passthrough: bool
    existing: Path
    nand_tar: bool = False
    embedded_config: bool = False
    signed: bool = False
    metadata: object = None
    optional_signature: bool = False
    original_tar: bool = False
    root_member_size: int = 0
    restriction: str = ""
    factory_customize: bool = False
    original_kernel: object = None
    gpt: object = None
    edited: bool = False

    def can_customize(self):
        return self.nand_tar and not self.restriction and (not self.signed or self.optional_signature)

    def can_embed_config(self):
        return self.can_customize() or self.factory_customize

    def output_suffix(self):
        if self.platform == "Qualcomm" and self.ubi:
            return "-factory.bin"
        if self.ubi is not None and not self.nand_tar and not self.original_tar and self.profile == "原始 UBI":
            return "-ubi.bin"
        if self.nand_tar or self.passthrough:
            return "-sysupgrade.bin"
        return ""

    def description(self):
        return f"{self.model} · {self.profile}"

    def overlay_present(self):
        vol=self.ubi and self.ubi.volumes.get("rootfs_data")
        return bool(vol and vol.entries)


def root_capabilities(root):
    with SquashFsImage.from_bytes(root) as fs:
        saved = fs.select("/"+squashcfg.ARCHIVE)
        hook = fs.select("/"+squashcfg.HOOK)
        embedded = bool(hook and hook.is_file and
                        ((saved and saved.is_file and hook.read_bytes()==squashcfg.SCRIPT)
                         or squashcfg.MARKER in hook.read_bytes()))
        boot = fs.select("/etc/init.d/boot")
        defaults = fs.select("/etc/uci-defaults")
        cfg = fs.select("/etc/config")
        first_boot = bool(boot and boot.is_file and b"uci_apply_defaults" in boot.read_bytes()
                          and defaults and defaults.is_dir and cfg and cfg.is_dir)
        sysupgrade = fs.select("/sbin/sysupgrade")
        upgrade = fs.select("/lib/upgrade")
        scripts = [sysupgrade]
        if upgrade and upgrade.is_dir:
            scripts.extend(node for node in upgrade if node.is_file and node.name.endswith(".sh"))
        signature_optional = bool(sysupgrade and sysupgrade.is_file and
                                  not any(fs.select(path) for path in ("/usr/bin/ucert","/bin/ucert","/usr/sbin/ucert")) and
                                  not any(re.search(r"\bREQUIRE_IMAGE_SIGNATURE\s*=", node.read_text(errors="replace"))
                                          for node in scripts if node and node.is_file))
    return embedded, first_boot, signature_optional


def identify(path, stack, report):
    with path.open("rb") as f:
        start=f.read(512)
    container=None
    passthrough=False
    meta=None
    signed=[]
    board=""
    tar_mode=start[257:262]==b"ustar"
    direct_fit=start[:4]==FIT
    if tar_mode:
        kernel,root,meta,board,unchanged=existing_tar(path,signed)
        passthrough=unchanged
    elif direct_fit:
        require(path.stat().st_size<=MAX_ROOT+32*1024**2,"FIT 太大。")
        raw=path.read_bytes()
        end,meta=metadata_tail(raw,signed)
        kernel=raw[:end]
        root=None
        passthrough=bool(meta)
    else:
        try:
            with path.open("rb") as head_file:
                head = head_file.read(1024 * 1024)
        except OSError:
            head = b""
        try:
            gpt_parts = parse_gpt(head)
        except Exception:
            gpt_parts = None
        if gpt_parts:
            return Image("eMMC", "eMMC GPT", f"GPT 分区（{len(gpt_parts)} 个）", "", path.stat().st_size,
                         {}, b"", b"", None, False, path, gpt=gpt_parts,
                         restriction="GPT 分区表/整盘镜像：可查看分区；暂不支持直接重打包，请使用 eMMC 升级包。")
        report("扫描 UBI 卷表和 LEB 映射…")
        container=stack.enter_context(UbiImage(path))
        require({"kernel","rootfs"}.issubset(container.volumes),"需要同时包含 kernel 和 rootfs 卷。")
        g=container.geometry
        report(f"PEB {g.peb//1024} KiB · LEB {g.leb//1024} KiB · UBI 偏移 0x{g.start:X}"
               + (f" · {g.page}+{g.spare} B 页 ({g.spare_mode})" if g.page else ""))
        for vol in container.volumes.values():
            report(f"卷 {vol.ident} {vol.name} · 映射 {len(vol.entries)} / 预留 {vol.reserved}")
        for label,count in container.notices.items():
            report(f"{label}：{count}")
        require(not (set(container.notices)-{"仅一份有效卷表","发现后续 UBI 区域，已按第一个区域导入"}),
                "部分 UBI 块异常，请先修复源镜像。")
        require(container.volumes["kernel"].high*g.leb<=32*1024**2
                and container.volumes["rootfs"].high*g.leb<=MAX_ROOT,"kernel 或 rootfs 超出支持大小。")
        kernel=container.read_volume("kernel",dense=True)
        root=container.read_volume("rootfs",dense=True)
    model,compat,partitions,kend,embedded=check_fit(kernel)
    if root is None:
        require(embedded is not None,"独立 kernel FIT 缺少根文件系统。")
        root=embedded
    else:
        require(not embedded,"检测到重复的根文件系统。")
        require(not kernel[kend:].strip(b"\x00\xff"),"FIT 内核末尾包含无法识别的数据。")
    root_size,release=check_root(root,report)
    require(compat,"设备树没有设备标识。")
    embedded_config, first_boot, optional_signature = root_capabilities(root[:root_size])
    if tar_mode:
        target = release.get("DISTRIB_TARGET", "")
        platform = "MTK" if target.startswith("mediatek/") else "OpenWrt"
        version = (meta or {}).get("version", {})
        devices = (meta or {}).get("supported_devices", [])
        metadata_match = (isinstance(version, dict) and isinstance(devices, list)
                          and version.get("board")==board and any(device in devices for device in compat))
        restriction = ""
        if not unchanged:
            restriction = "源升级包有额外的配置成员，无法确认其升级行为。"
        elif not metadata_match:
            restriction = "升级包的设备元数据与内核或目录无法相互确认。"
        elif not first_boot:
            restriction = "未识别到固件的 OpenWrt 首次启动配置流程。"
        elif signed and not optional_signature:
            restriction = "无法确认设备是否允许升级包去掉原签名。"
        capacity = partitions[0][2] if len(partitions)==1 else 0
        return Image(platform,model or compat[0],"sysupgrade TAR",board,capacity,release,kernel,root[:root_size],
                     None,passthrough,path,unchanged,embedded_config,bool(signed),meta,optional_signature,
                     original_tar=True,root_member_size=len(root),restriction=restriction)
    if direct_fit:
        matching = isinstance(meta,dict) and any(device in meta.get("supported_devices",[]) for device in compat)
        return Image("OpenWrt",model or compat[0],"FIT 固件",compat[0].replace(",","_"),0,release,
                     kernel[:kend],root[:root_size],None,matching,path,embedded_config=embedded_config,
                     signed=bool(signed),restriction="此 FIT 可读取配置，内嵌根文件系统暂未开放修改。")
    if compat[0] in (AX6,AX6_STOCK) and "qcom,ipq8074" in compat:
        require(container,"AX6 factory 需要带卷表和 NAND 参数的 UBI 或整片备份。")
        require(set(container.volumes)=={"kernel","rootfs","rootfs_data"},"AX6 UBI 布局与支持样本不符。")
        return Image("Qualcomm",model,"AX6 · NAND UBI",compat[0].replace(",","_"),0,
                     release,kernel[:kend],root[:root_size],container,False,path,
                     embedded_config=embedded_config,factory_customize=first_boot)
    expected = None
    capacity = partitions[0][2] if len(partitions)==1 else 0
    reason = "原始 UBI：可解包后从文件夹重打包为完整 UBI 分区镜像（-ubi.bin）。"
    if N60 in compat and "mediatek,mt7986a" in compat and len(partitions)==1:
        _,start,capacity = partitions[0]
        if (start==0x580000 and (container.geometry.peb,container.geometry.vid,container.geometry.data)==(131072,2048,4096)
                and release.get("DISTRIB_TARGET") in ("mediatek/filogic","mediatek/mt7986")):
            expected = KNOWN_MTK.get(capacity)
    if not expected and release.get("DISTRIB_TARGET","").startswith("mediatek/"):
        from device_tree import Fit, board_identity, nand_capacity, require_nand_upgrade
        try:
            _,nodes=fdt(Fit.parse(kernel).dtb)
            board,soc=board_identity(nodes)
            require(soc.startswith("mediatek,mt798"),"无法确认是 MT798x SPI NAND 板型。")
            require(capacity and nand_capacity(nodes)==capacity
                    and partitions[0][1]%g.peb==0 and capacity%g.peb==0,
                    "UBI 分区范围与实际擦除块大小不符。")
            require(set(container.volumes)<={"kernel","rootfs","rootfs_data"},
                    "备份含其他 UBI 卷，无法确认升级包布局。")
            require(optional_signature,"无法确认设备接受重建的升级包签名格式。")
            with SquashFsImage.from_bytes(root[:root_size]) as fs:
                require_nand_upgrade(fs,board)
        except FirmwareError as error:
            reason=f"原始 UBI 无法生成升级包：{error}"
        else:
            expected=board.replace(",","_")
            report(f"已核对 {board} 的 NAND 升级脚本，可生成 sysupgrade TAR。")
    if not expected:
        return Image("OpenWrt",model or compat[0],"原始 UBI",compat[0].replace(",","_"),0,release,
                     kernel[:kend],root[:root_size],container,False,path,embedded_config=embedded_config,
                     restriction=reason)
    return Image("MTK",model,f"UBI {capacity/1024**2:g} MiB · NAND TAR",expected,capacity,release,
                 kernel[:kend],root[:root_size],container,False,path,True,embedded_config,
                 restriction="" if first_boot else "未识别到固件的首次启动配置流程。")


def write_tar(image,out,root=None, *, new_envelope=False, kernel=None):
    root = image.root if root is None else root
    kernel = image.kernel if kernel is None else kernel
    if image.original_tar and not new_envelope:
        write_original_tar(image,out,root,kernel)
        return
    root = root+b"\0"*((-len(root))%1024)
    base="sysupgrade-"+image.board
    version={k:image.release.get(v,"") for k,v in {
        "dist":"DISTRIB_ID","version":"DISTRIB_RELEASE","revision":"DISTRIB_REVISION","target":"DISTRIB_TARGET"
    }.items()}
    require(all(version.values()),"根文件系统缺少生成 fwtool 元数据所需的版本信息。")
    version["board"]=image.board
    metadata=image.metadata or {"metadata_version":"1.1","compat_version":"1.0",
                                "supported_devices":[check_fit(kernel)[1][0]],"version":version}
    with tarfile.open(out,mode="w",format=tarfile.USTAR_FORMAT) as tar:
        directory=tarfile.TarInfo(base)
        directory.type=tarfile.DIRTYPE
        directory.mode=0o755
        tar.addfile(directory)
        for name,payload in (("CONTROL",("BOARD="+image.board+"\n").encode()),("kernel",kernel),("root",root)):
            entry=tarfile.TarInfo(base+"/"+name)
            entry.size=len(payload)
            entry.mode=0o644
            tar.addfile(entry,io.BytesIO(payload))
    append_metadata(out, metadata)
    checked_kernel,fs,returned,board,_=existing_tar(out)
    require(board==image.board and returned==metadata and checked_kernel==kernel and fs==root,
            "导出固件复验失败。")


def write_original_tar(image, out, root, kernel):
    root += b"\0" * ((-len(root)) % 1024)
    with open_upgrade_tar(image.existing) as (source,base,read,meta,board,_):
        expected_kernel = image.original_kernel if image.original_kernel is not None else image.kernel
        require(board==image.board and meta==image.metadata and read("kernel",32*1024**2)==expected_kernel,
                "源升级包发生变化，请重新导入。")
        control = read("CONTROL",4096)
        expected_control = control
        with tarfile.open(out,mode="w",format=tarfile.USTAR_FORMAT) as target:
            for member in source.getmembers():
                payload = source.extractfile(member) if member.isfile() else None
                if member.name in (base+"/kernel",base+"/root"):
                    content = kernel if member.name.endswith("/kernel") else root
                    member.size = len(content)
                    payload = io.BytesIO(content)
                elif member.name == base+"/CONTROL":
                    text = control.decode("ascii","replace")
                    lines = [line for line in text.splitlines() if not line.startswith("BOARD=")]
                    lines.append("BOARD="+image.board)
                    content = ("\n".join(lines)+"\n").encode()
                    member.size = len(content)
                    payload = io.BytesIO(content)
                    expected_control = content
                target.addfile(member,payload)
    append_metadata(out,meta)
    with open_upgrade_tar(out) as (_,_,read,meta,board,_):
        require(board==image.board and meta==image.metadata and read("CONTROL",4096)==expected_control
                and read("kernel",32*1024**2)==kernel and read("root",MAX_ROOT)==root,
                "导出升级包的设备信息、内核或根文件系统复验失败。")


def append_metadata(out, metadata):
    body=b"\0"*8+json.dumps(metadata,separators=(",",":")).encode()+b"\n"
    checksum=0
    with out.open("rb") as file:
        for block in iter(lambda:file.read(1024**2),b""):
            checksum=zlib.crc32(block,checksum)
    checksum=zlib.crc32(body,checksum)^0xffffffff
    with out.open("ab") as file:
        file.write(body+struct.pack(">4sIB3xI",b"FWx0",checksum,1,len(body)+16))


def overlay_path(image,temp,report):
    require(image.overlay_present(),"源镜像没有可用的 rootfs_data。请提供 OpenWrt 配置备份，或取消保留。")
    vol=image.ubi.volumes["rootfs_data"]
    require(vol.high*image.ubi.geometry.leb<=256*1024**2,"rootfs_data 映射超出 256 MiB 支持上限。")
    dest=temp/"overlay.ubifs"
    with dest.open("wb") as file:
        image.ubi.write_volume("rootfs_data",file)
    require(vol.pad==0 and vol.typ==1,"不支持该 UBIFS 卷布局。")
    with dest.open("rb") as file:
        head=file.read(4096)
    require(head[:4]==UBIFS and be32(head,0)==0x31181006 and len(head)==4096 and
            crc(head[8:])==struct.unpack_from("<I",head,4)[0],"UBIFS 超级块校验失败。")
    leb_size=struct.unpack_from("<I",head,36)[0]
    leb_count,max_lebs=struct.unpack_from("<II",head,40)
    require(leb_size==image.ubi.geometry.leb and vol.high<=leb_count<=vol.reserved and max_lebs>=leb_count,
            "UBIFS 容量与源卷表不一致。")
    with dest.open("rb") as file, mmap.mmap(file.fileno(),0,access=mmap.ACCESS_READ) as data:
        offset=0
        while (offset:=data.find(UBIFS,offset))!=-1:
            if offset%8==0 and offset+24<=len(data):
                checksum,_,size,kind=struct.unpack_from("<IQIB",data,offset+4)
                if kind<=13 and 24<=size<=leb_size-offset%leb_size and offset+size<=len(data):
                    require(crc(data[offset+8:offset+size])==checksum,
                            f"UBIFS 数据 CRC 错误，LEB {offset//leb_size}。")
            offset+=4
    report("正在读取 UBIFS 主节点和已提交目录…")
    return dest


def overlay_settings(image,temp,report,collect=True, include_shadow=False):
    source=overlay_path(image,temp,report)
    reader=ubi_file(str(source),image.ubi.geometry.leb)
    try:
        fs=ubifs(reader)
        require(fs.master_node is not None and fs.master_node2 is not None,"UBIFS 主节点缺失。")
        master=fs.master_node
        other=fs.master_node2
        require(fs.leb_size==image.ubi.geometry.leb and
                (master.cmt_no,master.root_lnum,master.root_offs)==(other.cmt_no,other.root_lnum,other.root_offs),
                "UBIFS 的两份主节点不一致。")
        inodes,bad={},[]
        walk.index(fs,master.root_lnum,master.root_offs,inodes,bad)
        require(not bad and 1 in inodes,"UBIFS 索引无法完整读取。")
        if not collect:
            return {}
        def locate(parent, name):
            return next((dent.inum for dent in inodes.get(parent,{}).get("dent",[]) if dent.name==name),None)
        upper=locate(1,"upper")
        etc=locate(upper if upper is not None else 1,"etc")
        config=locate(etc,"config")
        require(config is not None,"UBIFS 的已提交目录中没有 /etc/config。")
        entries={}
        total=0
        files = [(dent, "etc/config/" + dent.name) for dent in inodes[config].get("dent", [])]
        if include_shadow:
            files += [(dent, "etc/shadow") for dent in inodes[etc].get("dent", []) if dent.name == "shadow"]
        for dent, path in files:
            name=dent.name
            if not re.fullmatch(r"[A-Za-z0-9_.-]+",name) or name.startswith("."):
                continue
            inode=inodes[dent.inum]["ino"]
            if not stat.S_ISREG(inode.mode) or not inode.size:
                continue
            require(inode.size<=2*1024**2 and total+inode.size<=CONFIG_LIMIT,"配置文件超出支持大小。")
            value=process_reg_file(fs,inodes[dent.inum],path,inodes)
            require(value is not None and len(value)==inode.size,f"配置 {name} 的 UBIFS 数据长度错误。")
            if b"\0" not in value:
                entries[path]=(inode,value)
                total+=len(value)
        require(entries,"UBIFS 中没有可导出的 UCI 配置。")
        if master.flags&1:
            report("UBIFS 标记为未正常卸载。提取的是已提交数据。")
        return entries
    finally:
        reader.close()


def backup_check(path, require_settings=True):
    require(path.stat().st_size<=CONFIG_LIMIT,"配置包大于 32 MiB。")
    names={}
    total=0
    with tarfile.open(path,"r:gz") as tar:
        for member in tar:
            name=member.name.removeprefix("./").rstrip("/")
            if name in ("",".") and member.isdir():
                continue
            parts=name.split("/")
            require(not name.startswith("/") and all(p not in ("",".","..") and "\\" not in p for p in parts)
                    and name not in names,"配置包路径不安全或有重复。")
            require(member.isfile() or member.isdir() or member.issym(),"配置包含不支持的文件类型。")
            if member.issym():
                target=PurePosixPath(member.linkname)
                require(not target.is_absolute() and "\\" not in member.linkname,"配置包符号链接不安全。")
                depth=len(parts)-1
                for part in target.parts:
                    depth += -1 if part==".." else 1
                    require(depth>=0,"配置包符号链接越界。")
            if member.isfile():
                total+=member.size
                require(total<=CONFIG_LIMIT and len(tar.extractfile(member).read())==member.size,"配置包数据异常。")
            names[name]=member
            require(len(names)<=5000,"配置包条目过多。")
    for name in names:
        require(not any(str(parent) in names and names[str(parent)].issym() for parent in PurePosixPath(name).parents),
                "配置包试图写入符号链接下的文件。")
    require(not require_settings or any(n.startswith("etc/config/") and m.isfile() for n,m in names.items()),
            "配置包中没有 etc/config 文件。")
    return len(names)


def write_backup(path, entries):
    with tarfile.open(path,"w:gz",format=tarfile.USTAR_FORMAT) as tar:
        for name,(inode,value) in sorted(entries.items()):
            entry=tarfile.TarInfo(name)
            entry.uid=inode.uid
            entry.gid=inode.gid
            entry.mode=stat.S_IMODE(inode.mode)&0o777
            entry.mtime=inode.mtime_sec
            entry.size=len(value)
            tar.addfile(entry,io.BytesIO(value))
    require(backup_check(path)==len(entries),"生成的配置包复验失败。")


def load_config(backup, options):
    backup_check(backup, require_settings=False)
    settings, scripts, shadow = {}, {}, b""
    with tarfile.open(backup, "r:gz") as source:
        for member in source:
            name = member.name.removeprefix("./")
            if not member.isfile():
                continue
            if re.fullmatch(r"etc/config/[A-Za-z0-9_][A-Za-z0-9_.-]*", name):
                settings[name] = source.extractfile(member).read()
            elif name == "etc/shadow" and options.root_password:
                shadow = source.extractfile(member).read()
            elif re.fullmatch(r"etc/uci-defaults/[A-Za-z0-9_][A-Za-z0-9_.-]*", name):
                require(options.trust_scripts, "配置包包含首次启动脚本。确认来源可信后，勾选允许执行配置包内的脚本。")
                require(member.size <= 128 * 1024, "首次启动脚本过大。")
                data = source.extractfile(member).read().replace(b"\r\n", b"\n")
                require(data and b"\0" not in data, "首次启动脚本不是文本。")
                scripts[name.rsplit("/", 1)[1]] = data
            elif name in squashcfg.MEMBERS:
                require(False, "此文件是工具生成的首启包，请用 sysupgrade -f 使用。若需重新嵌入，请选择原始备份。")
    require(settings or scripts or (shadow and options.root_password),
            "配置包中没有可导入的 UCI 文件、已授权脚本或 root 密码。")
    return settings, scripts, shadow


def archive_bytes(files):
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode="w:gz", format=tarfile.USTAR_FORMAT) as dest:
        for name, (data, mode) in sorted(files.items()):
            entry = tarfile.TarInfo(name)
            entry.mode, entry.size = mode, len(data)
            dest.addfile(entry, io.BytesIO(data))
    return payload.getvalue()


def custom_files(image, retain, backup, options, temp, report, *, drop_network=False):
    settings, scripts, shadow = {}, {}, b""
    inherited_password = ""
    if image.embedded_config and not backup:
        with SquashFsImage.from_bytes(image.root) as fs:
            record = fs.select("/" + squashcfg.PREVIEW)
            if record and record.is_file and record.size <= 32768:
                previous = json.loads(record.read_bytes())
                require(isinstance(previous, dict), "已有首启配置记录格式异常。")
                inherited_password = previous.get("root_hash", "")
                if inherited_password:
                    require(isinstance(inherited_password, str), "已有 root 密码记录异常。")
                    inherited_password = root_hash(("root:" + inherited_password + ":0:0:99999:7:::").encode())
                changes = {key: previous[key] for key in ("address","mask","hostname")
                           if previous.get(key) and not getattr(options,key)}
                if not options.wifi_key and previous.get("wifi_key"):
                    changes.update(wifi_key=previous["wifi_key"], ssids=tuple(previous.get("ssids", ())),
                                   secure_open=previous.get("secure_open", False))
                options = replace(options, **changes)
            if not (retain and image.overlay_present()):
                embedded = fs.select("/" + squashcfg.ARCHIVE)
                if embedded and embedded.is_file:
                    require(embedded.size<=CONFIG_LIMIT,"源固件内置的配置包过大。")
                    total=0
                    with tarfile.open(fileobj=io.BytesIO(embedded.read_bytes()), mode="r:gz") as tar:
                        for member in tar:
                            total+=member.size
                            require(total<=CONFIG_LIMIT,"源固件内置的配置包解压后过大。")
                            if member.isfile() and re.fullmatch(r"etc/config/[A-Za-z0-9_][A-Za-z0-9_.-]*", member.name):
                                settings[member.name] = tar.extractfile(member).read()
                retain = False
            hooks = fs.select("/etc/.ubi-repacker-hooks")
            if hooks and hooks.is_dir:
                scripts = {node.name: node.read_bytes() for node in hooks if node.is_file
                           and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", node.name)}
    if backup:
        settings, scripts, shadow = load_config(backup, options)
    elif (retain or options.root_password) and image.overlay_present():
        entries = overlay_settings(image, temp, report, include_shadow=options.root_password)
        settings = {name: data for name, (_, data) in entries.items()
                    if retain and name.startswith("etc/config/")}
        shadow = entries.get("etc/shadow", (None, b""))[1]
    elif retain:
        raise FirmwareError("源镜像没有可用的配置，请选择 OpenWrt 配置备份。")
    password = root_hash(shadow) if options.root_password and shadow else inherited_password
    if options.root_password:
        require(password, "备份中没有可迁移的 root 密码哈希。")
    if drop_network and settings.pop("etc/config/network", None) is not None:
        report("已跳过备份中的旧网口配置，按新映射生成网络。自定义 LAN IP 仍会应用。")
    for name, data in settings.items():
        require(b"\0" not in data, f"配置 {name} 包含二进制数据。")
    files = {}
    if settings:
        files[squashcfg.ARCHIVE] = (archive_bytes({n: (d, 0o600) for n, d in settings.items()}), 0o600)
        report(f"将 {len(settings)} 个 /etc/config 文件写入首启配置。")
    for name, data in sorted(scripts.items()):
        files["etc/.ubi-repacker-hooks/" + name] = (data, 0o600)
    preview_values = {key: getattr(options, key) for key in ("address","mask","hostname","wifi_key","ssids","secure_open")
                      if getattr(options, key)}
    if password:
        preview_values["root_hash"] = password
    if scripts or settings or preview_values:
        files[squashcfg.PREVIEW] = (json.dumps(preview_values, ensure_ascii=False).encode(), 0o600)
    if settings or scripts or options.active():
        files[squashcfg.HOOK] = (hook(options, archive=bool(settings), password=password,
                                      imported_scripts=tuple(sorted(scripts))), 0o600)
    if options.banner_mode != "keep":
        banner = (options.banner.rstrip("\n") + "\n").encode() if options.banner_mode == "custom" else b""
        files["etc/banner"] = (banner, 0o644)
    if options.display:
        with SquashFsImage.from_bytes(image.root) as fs:
            for name, field in (("etc/openwrt_release", "DISTRIB_DESCRIPTION"), ("usr/lib/os-release", "PRETTY_NAME")):
                node = fs.select("/" + name)
                if not node or not node.is_file:
                    continue
                lines = node.read_text(errors="replace").splitlines()
                if field == "PRETTY_NAME":
                    value = '"' + re.sub(r'([\\`"$])', r'\\\1', options.display) + '"'
                else:
                    import shlex
                    value = shlex.quote(options.display)
                updated = [line for line in lines if not line.startswith(field + "=")]
                updated.append(field + "=" + value)
                files[name] = (("\n".join(updated) + "\n").encode(), 0o644)
    return files


def read_preview(image, backup, report):
    sources = {}
    overrides = {}
    with SquashFsImage.from_bytes(image.root) as fs:
        for path in ("etc/config/network", "etc/config/wireless", "etc/config/system", "etc/banner",
                     "bin/config_generate"):
            node = fs.select("/" + path)
            if node and node.is_file:
                sources[path] = node.read_text(errors="replace")
        wifi=fs.select("/lib/wifi")
        if wifi and wifi.is_dir:
            for node in wifi:
                if node.is_file and node.name.endswith(".sh") and node.size<=256*1024:
                    sources["lib/wifi/"+node.name] = node.read_text(errors="replace")
        preview = fs.select("/" + squashcfg.PREVIEW)
        if preview and preview.is_file and image.embedded_config and preview.size <= 32768:
            try:
                overrides = json.loads(preview.read_bytes())
            except (ValueError, UnicodeError):
                pass
        archive = fs.select("/" + squashcfg.ARCHIVE)
        if archive and archive.is_file and image.embedded_config:
            with tarfile.open(fileobj=io.BytesIO(archive.read_bytes()), mode="r:gz") as tar:
                for path in ("etc/config/network", "etc/config/wireless", "etc/config/system"):
                    try:
                        stream = tar.extractfile(path)
                    except KeyError:
                        continue
                    if stream:
                        sources[path] = stream.read().decode("utf-8", "replace")
    if backup:
        backup_check(backup, require_settings=False)
        with tarfile.open(backup, "r:gz") as tar:
            for member in tar:
                path = member.name.removeprefix("./")
                if member.isfile() and path in ("etc/config/network", "etc/config/wireless", "etc/config/system"):
                    sources[path] = tar.extractfile(member).read().decode("utf-8", "replace")
    elif image.overlay_present():
        with tempfile.TemporaryDirectory(prefix="ubi-preview-") as directory:
            try:
                entries = overlay_settings(image, Path(directory), report)
            except (FirmwareError, SystemExit):
                report("未能读取可写层配置，显示固件默认值。")
            else:
                for path in ("etc/config/network", "etc/config/wireless", "etc/config/system"):
                    if path in entries:
                        sources[path] = entries[path][1].decode("utf-8", "replace")
    result = preview_settings(sources, image.release.get("DISTRIB_DESCRIPTION", ""))
    if isinstance(overrides, dict) and not backup:
        for key in ("address", "mask", "hostname"):
            if isinstance(overrides.get(key), str):
                result[key] = overrides[key]
        key = overrides.get("wifi_key")
        if isinstance(key,str):
            selected = overrides.get("ssids", [])
            if not isinstance(selected,list):
                selected=[]
            result["aps"] = [(ssid, "psk2" if enc=="none" else enc, key)
                             if (not selected or ssid in selected) and (enc.startswith(("psk","sae")) or enc=="none" and overrides.get("secure_open")) else (ssid,enc,old)
                             for ssid,enc,old in result["aps"]]
            keys = {old for _,_,old in result["aps"]}
            result["wifi_key"] = keys.pop() if len(keys)==1 else ""
    return result


def check_sysupgrade_capacity(image,root, *, kernel=None, layout=None, report=None):
    require(len(root)<=MAX_ROOT,"重打包后的根文件系统超过 450 MiB 上限。")
    kernel = image.kernel if kernel is None else kernel
    if layout:
        layout.check_image(kernel,root)
        return
    if image.original_tar:
        # A DT partition does not establish the writable NAND geometry or free space.
        # Allow growth up to the 450 MiB build limit even when the source partition
        # table cannot confirm enough space; the caller is warned to verify it.
        padded = (len(root)+1023)//1024*1024
        original_kernel = image.original_kernel if image.original_kernel is not None else image.kernel
        needed = len(kernel) + padded
        if padded <= image.root_member_size and len(kernel) <= len(original_kernel):
            return
        require(needed<=MAX_ROOT,"重打包后的根文件系统超过 450 MiB 上限。")
        if image.capacity and needed+2*1024**2<=image.capacity:
            return
        if report is not None:
            known = f"{image.capacity/1024**2:.0f} MiB" if image.capacity else "未知"
            report(f"警告：重打包后约 {needed/1024**2:.0f} MiB，超过源分区可确认容量（{known}）；"
                   "已按 450 MiB 上限允许生成，请自行确认目标分区空间。")
        return
    else:
        leb = image.ubi.geometry.leb
        padded = (len(root)+1023)//1024*1024
        blocks = (len(kernel)+leb-1)//leb + (padded+leb-1)//leb
        require((blocks+9)*image.ubi.geometry.peb<=image.capacity,"重打包后的固件超过分区容量。")


def export_config(image, destination, backup, options, report):
    destination = destination.resolve()
    require(destination.name.lower().endswith((".tar.gz", ".tgz")), "配置文件名须以 .tar.gz 或 .tgz 结尾。")
    require(not destination.exists(), "输出文件已存在，请另选文件名。")
    first_boot = options.active()
    with tempfile.TemporaryDirectory(prefix=".ubi-config-", dir=destination.parent) as directory:
        temp = Path(directory)
        archive = temp / "config.tar.gz"
        if first_boot:
            files = custom_files(image, image.overlay_present(), backup, options, temp, report)
            files.pop(squashcfg.PREVIEW, None)
            # A sysupgrade -f archive is restored into the writable layer.
            script, mode = files[squashcfg.HOOK]
            script = script.replace(b"/rom/etc/.ubi-repacker-", b"/etc/.ubi-repacker-")
            cleanup = b"rm -f /etc/.ubi-repacker-config.tar.gz /etc/.ubi-repacker-hooks/*\n"
            files[squashcfg.HOOK] = (script.removesuffix(b"exit 0\n") + cleanup + b"exit 0\n", mode)
            archive.write_bytes(archive_bytes(files))
            require(backup_check(archive, require_settings=False)==len(files), "首启配置包复验失败。")
        elif backup:
            shutil.copyfile(backup, archive)
            backup_check(archive, require_settings=False)
            with tarfile.open(archive, "r:gz") as source:
                first_boot = any(m.name.removeprefix("./").startswith("etc/uci-defaults/") and m.isfile()
                                 for m in source)
        elif image.overlay_present():
            entries = overlay_settings(image, temp, report)
            write_backup(archive, entries)
            report(f"已导出 {len(entries)} 个 /etc/config 文件，可在 LuCI 恢复。")
        elif image.embedded_config:
            with SquashFsImage.from_bytes(image.root) as fs:
                saved = fs.select("/" + squashcfg.ARCHIVE)
                require(saved and saved.is_file and saved.size<=CONFIG_LIMIT,
                        "固件没有可单独恢复的 UCI 备份。可设置自定义选项生成首启配置包。")
                archive.write_bytes(saved.read_bytes())
            backup_check(archive)
        else:
            raise FirmwareError("固件没有可提取的已保存配置。请选择已有备份，或设置自定义选项生成首启配置包。")
        archive.rename(destination)
    return destination, first_boot


def verify_factory(path,image,include_overlay,root=None):
    with UbiImage(path) as built:
        require(not built.notices and set(built.volumes)==set(image.ubi.volumes),"factory 输出卷表复验失败。")
        for name in ("kernel","rootfs","rootfs_data"):
            src=image.ubi.volumes[name]
            dst=built.volumes[name]
            if name=="rootfs" and root is not None:
                width=built.geometry.leb
                expected=root.ljust((len(root)+width-1)//width*width,b"\xff")
                require(dst.reserved==len(expected)//width and built.read_volume(name,dense=True)==expected,
                        "factory 的新 rootfs 卷复验失败。")
                continue
            if name=="rootfs_data" and not include_overlay:
                require(not dst.entries and dst.flags==1,"factory 空 overlay 复验失败。")
                continue
            require(set(src.entries)==set(dst.entries),"factory LEB 映射复验失败。")
            for logical in src.entries:
                require(built.payload(dst,logical)==image.ubi.payload(src,logical),"factory LEB 内容复验失败。")


def output_name(name,suffix):
    for ending in ("-sysupgrade.bin","-factory.bin",".bin"):
        if name.lower().endswith(ending):
            name=name[:-len(ending)]
            break
    return (name or "firmware")+suffix


def stock_factory_peb_budget(image):
    if image.board!="redmi_ax6-stock":
        return None
    ubi=image.ubi
    geometry=ubi.geometry
    kernel,rootfs,overlay=(ubi.volumes[name] for name in ("kernel","rootfs","rootfs_data"))
    if (geometry.start or geometry.page or overlay.entries or overlay.flags!=1 or overlay.reserved!=9
            or len(ubi.raw)!=(2+kernel.high+rootfs.high)*geometry.peb):
        return None
    # The stock slots are 35.75 MiB. Reserve 2 layout PEBs, 2 for UBI
    # wear-leveling/atomic changes, and 40 for bad blocks on a 256 MiB NAND.
    return AX6_STOCK_SLOT//geometry.peb-44


def repair_kernel_wifi(kernel, report):
    """Apply the built-in Wi-Fi/CPU match rule to a kernel FIT before export."""
    if not kernel:
        return kernel
    try:
        from wifi_support import strip_mode
    except Exception:
        strip_mode = lambda: False
    if strip_mode():
        return kernel
    try:
        from kernel_fit import KernelFit, repack
        from wifi_support import repair_wifi_dtb
        fit=KernelFit.parse(kernel)
        tree=fit.tree(fit.default_tree)
        repaired,changed=repair_wifi_dtb(tree,report)
        if not changed or repaired==tree:
            return kernel
        result=repack(fit,fit.default_tree,repaired)
        check_fit(result)
        report("Wi-Fi 与 CPU 不匹配：已替换内核 DTS 中的内置 Wi-Fi 节点。")
        return result
    except Exception as error:
        report(f"Wi-Fi DTS 检查/替换跳过：{error}")
        return kernel


def repair_rootfs_wifi(root, kernel, release, temp, report):
    """Repair missing/incompatible Wi-Fi firmware based on actual rootfs files."""
    if not root or not kernel:
        return root
    try:
        from kernel_fit import KernelFit
        from wifi_support import plan_wifi_files
        fit=KernelFit.parse(kernel)
        tree=fit.tree(fit.default_tree)
        files,remove,_target=plan_wifi_files(root,tree,report=report,release=release)
        if not files and not remove:
            return root
        return squashcfg.rebuild(root,files,temp,report,remove=remove,clear_custom=False)
    except Exception as error:
        report(f"Wi-Fi 固件文件修复跳过：{error}")
        return root


def export(image, destination, retain, backup, report, options=None, *, workspace=None, device=None, migration=None,
           replace_existing=False, force=False, storage=""):
    options = options or Options()
    if migration is not None:
        # DTS/迁移导出只替换设备树：不强制导入或生成配置包，也不携带“保留配置”。
        options = Options()
        retain = False
        backup = None
        report("DTS/迁移导出：不写入自定义配置或保留配置。")
    if workspace is not None:
        from kernel_workspace import apply_kernel
        image = apply_kernel(image, workspace, report)
    changed_device = device is not None and device.active()
    raw_ubi = (image.ubi is not None and not image.nand_tar and not image.original_tar
               and image.profile == "原始 UBI")
    if raw_ubi:
        options = Options()
        retain = False
        backup = None
        changed_device = False
    customizable=image.can_customize() or bool(migration and root_capabilities(image.root)[1]) or force
    require(not changed_device or customizable, "设备与登录设置需要可重打包的 OpenWrt NAND sysupgrade 固件。")
    require(not options.active() or customizable or image.factory_customize,
            "此格式请使用独立 config.tar.gz 导出。")
    suffix="-ubi.bin" if raw_ubi else ("-sysupgrade.bin" if migration else image.output_suffix())
    require(suffix,image.restriction or "无法确认源固件的输出封装。")
    require(raw_ubi or workspace is None or customizable or suffix=="-factory.bin",
            image.restriction or "此固件可解包，当前无法从修改后的文件夹生成整机镜像。")
    require(raw_ubi or not retain or customizable or suffix=="-factory.bin",
            image.restriction or "此固件请使用独立配置包。")
    destination=destination.resolve()
    if not destination.name.lower().endswith(suffix):
        destination=destination.with_name(output_name(destination.name,suffix))
    require(destination.name.lower().endswith(suffix),f"文件名请以 {suffix} 结尾。")
    require(destination!=image.existing.resolve(),"请选择与源固件不同的输出文件。")
    require(not destination.exists() or (replace_existing and destination.is_file()),
            "输出文件已存在，请另选文件名。")
    sidecar=destination.with_name(destination.name.removesuffix(".bin")+"-backup.tar.gz")
    if retain and suffix=="-factory.bin":
        require(not sidecar.exists(),"同名配置包已存在，请另选输出文件名。")
    embedded=False
    kernel, layout = image.kernel, None
    if not migration and changed_device and (device.model or device.nand or device.ubi):
        from device_settings import prepare_kernel
        kernel, layout = prepare_kernel(device,image,report)
    temp_parent = Path(tempfile.gettempdir()) if raw_ubi else destination.parent
    with tempfile.TemporaryDirectory(prefix=".ubibuilder-",dir=temp_parent) as directory:
        temp=Path(directory)
        image_tmp=temp/"image.bin"
        config_tmp=temp/"config.tar.gz"
        edited_root=None
        if workspace is not None:
            from rootfs_workspace import rebuild_workspace
            work=temp/"edited-rootfs"
            work.mkdir()
            edited_root=rebuild_workspace(image.root,workspace,work,report)
            require(len(edited_root)<=MAX_ROOT,"重打包后的根文件系统超过大小限制。")
            if image.signed:
                report("根文件系统已修改，输出将重算固件校验并移除失效的升级包签名。")
        if raw_ubi:
            from ubi_writer import write_ubi
            root = image.root if edited_root is None else edited_root
            write_ubi(image,root,image_tmp,report)
            if destination.exists():
                destination.unlink()
            shutil.move(str(image_tmp),str(destination))
            return [destination],False
        if suffix=="-factory.bin":
            include_overlay=False
            if options.active():
                from_root=image.root if edited_root is None else edited_root
                has_embedded,first_boot,_=root_capabilities(from_root)
                require(first_boot,"无法确认此根文件系统的 OpenWrt 首次启动流程。")
                files=custom_files(replace(image,root=from_root,embedded_config=has_embedded),
                                   retain,backup,options,temp,report)
                edited_root=squashcfg.rebuild(from_root,files,temp,report)
                embedded=True
                if retain and image.overlay_present():
                    report("自定义 factory 将配置写入首启恢复包，并创建新的 rootfs_data 卷。")
            elif retain and backup:
                count=backup_check(backup)
                shutil.copyfile(backup,config_tmp)
                report(f"独立配置包已检查：{count} 个条目。")
            elif retain:
                include_overlay=embedded=image.overlay_present()
                try:
                    entries=overlay_settings(image,temp,report)
                except FirmwareError as error:
                    if not embedded or "没有 /etc/config" not in str(error) and "没有可导出的 UCI" not in str(error):
                        raise
                    report("原 UBIFS 中没有单独可导出的 UCI 配置，仍保留完整 overlay。")
                else:
                    write_backup(config_tmp,entries)
                    report(f"已导出 {len(entries)} 个 UCI 文件。")
            report("构建紧凑 factory UBI，并复查全部卷数据…")
            budget=stock_factory_peb_budget(image) if edited_root is not None else None
            if budget is not None:
                report("按 AX6 原厂分区校验容量，已预留 UBI 元数据和坏块空间。")
            with image_tmp.open("wb") as out:
                factory_image(out,image.ubi,include_overlay,root=edited_root,available_pebs=budget)
            verify_factory(image_tmp,image,include_overlay,root=edited_root)
            if include_overlay:
                report("factory 已包含原始 rootfs_data 映射与日志。")
        elif migration or changed_device or retain or options.active() or edited_root is not None:
            root = image.root if edited_root is None else edited_root
            has_embedded,first_boot,_ = root_capabilities(root)
            config_image = replace(image,root=root,embedded_config=has_embedded)
            plan=None
            if migration:
                from device_tree import plan_migration
                plan=plan_migration(migration,root,device,report)
                kernel,layout=plan.kernel,plan.layout
                kernel=repair_kernel_wifi(kernel,report)
            network_changed=bool(plan and plan.network_changed)
            new_password=bool(device and device.password_hash is not None)
            if new_password:
                options = replace(options,root_password=False)
            regenerate_config=options.active() or bool(retain and (backup or image.overlay_present() or not has_embedded))
            require(not (regenerate_config or new_password) or first_boot, "无法确认此根文件系统的 OpenWrt 首次启动流程。")
            files=dict(plan.files) if plan else {}
            remove=set(plan.remove) if plan else set()
            if regenerate_config:
                files.update(custom_files(config_image,retain,backup,options,temp,report,drop_network=network_changed))
            elif network_changed and has_embedded:
                from device_tree import network_safe_config
                with SquashFsImage.from_bytes(root) as fs:
                    network_safe_config(fs,files,report)
            if new_password:
                from device_settings import password_files
                files.update(password_files(root,device.password_hash))
                report("已设置固件默认 root 登录方式及首次启动脚本。")
            if regenerate_config or files or network_changed or remove:
                if network_changed:
                    remove.update({"etc/config/network","etc/board.json"})
                root=squashcfg.rebuild(root,files,temp,report,remove=remove,clear_custom=regenerate_config)
            if image.signed:
                report("已重建升级包校验并移除原升级包签名。")
            if plan and not layout:
                if storage=="emmc":
                    require(len(root)<=MAX_ROOT,"重打包后的根文件系统超过 450 MiB 上限。")
                elif plan.capacity:
                    needed=len(root)+len(kernel)+max(4*1024**2,plan.capacity//16)
                    require(len(root)<=MAX_ROOT,"重打包后的根文件系统超过 450 MiB 上限。")
                    if needed>plan.capacity:
                        report(f"警告：输出约 {needed/1024**2:.0f} MiB，超过目标 UBI 分区声明容量"
                               f"（{plan.capacity/1024**2:.0f} MiB）；已按 450 MiB 上限允许生成，"
                               "请确认目标分区空间。")
                else:
                    report("未识别目标存储容量，已跳过容量检查（跨存储模式）。")
            elif storage=="emmc":
                require(len(root)<=MAX_ROOT,"重打包后的根文件系统超过 450 MiB 上限。")
            else:
                check_sysupgrade_capacity(image,root,kernel=kernel,layout=layout,report=report)
            write_tar(plan.image if plan else image,image_tmp,root=root,kernel=kernel,
                      new_envelope=bool(plan and plan.new_envelope))
            if plan:
                report("DTS、根文件系统和升级包已通过离线复验。")
            embedded = bool(regenerate_config or new_password or has_embedded)
        elif image.passthrough and not image.edited:
            report("现有升级包已通过格式检查，原样保留设备元数据和签名。")
            shutil.copyfile(image.existing,image_tmp)
        else:
            report("重建 sysupgrade TAR 并复查 fwtool 元数据…" if storage=="emmc"
                   else "重建 NAND TAR 并复查 fwtool 元数据…")
            kernel=repair_kernel_wifi(kernel,report)
            root=repair_rootfs_wifi(image.root,kernel,image.release,temp,report)
            if root!=image.root:
                image=replace(image,root=root,edited=True)
            if image.edited:
                if storage=="emmc":
                    require(len(root)<=MAX_ROOT,"重打包后的根文件系统超过 450 MiB 上限。")
                else:
                    check_sysupgrade_capacity(image,root,kernel=kernel,report=report)
            write_tar(image,image_tmp,root=root,kernel=kernel)
        written=[]
        try:
            if config_tmp.exists():
                config_tmp.rename(sidecar)
                written.append(sidecar)
            if replace_existing:
                image_tmp.replace(destination)
            else:
                image_tmp.rename(destination)
            written.insert(0,destination)
        except OSError:
            for file in written:
                file.unlink()
            raise
    return written,embedded
