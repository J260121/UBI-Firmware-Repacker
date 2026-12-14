"""DTS editing and unsigned kernel FIT updates."""
from dataclasses import dataclass, replace
import fnmatch
import gzip
import hashlib
import io
import lzma
import os
from pathlib import Path
import re
import struct
import subprocess
import tarfile
import tempfile
import zlib

import firmware as fw
from firmware import FirmwareError, fdt, require, strings

TOOLS = Path(__file__).with_name("dts-tools")
DT_LIMIT = 2 * 1024**2
PORT = re.compile(r"/(?:ethernet-)?port@[\da-fA-F]+$")
MAC = re.compile(r"/mac@([0-9]+)$")
IFACE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,14}")
BOARD = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9,_.+-]*")


def cell(n):
    return struct.pack(">I", n)


def pad(data, alignment=4):
    return data + b"\0" * (-len(data) % alignment)


def value(props, name):
    return strings(props.get(name, b""))[0]


def dtc(data, source, target):
    require(0 < len(data) <= DT_LIMIT, "设备树大小超出支持范围。")
    if source == "dts":
        require(not re.search(rb"/(?:include|incbin)/|(?:^|\n)\s*#\s*include\b", data),
                "请使用完整 DTS。含 include/incbin 的源码需要先在 OpenWrt 构建环境预处理。")
    exe = TOOLS / "dtc.exe" if os.name == "nt" else "dtc"
    with tempfile.TemporaryDirectory(prefix="ubi-dtc-") as folder:
        temp = Path(folder)
        (temp / "source").write_bytes(data)
        try:
            result = subprocess.run([str(exe), "-I", source, "-O", target, "-o", "result", "source"],
                                    cwd=temp, capture_output=True, timeout=25,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.TimeoutExpired) as error:
            raise FirmwareError(f"设备树编译器无法完成处理：{error}") from error
        require(result.returncode==0, "设备树语法错误：\n" + result.stderr.decode("utf-8","replace")[:1600])
        output = temp / "result"
        require(output.stat().st_size<=DT_LIMIT, "生成的设备树超出大小限制。")
        return output.read_bytes()


@dataclass
class Fit:
    raw: bytes
    total: int
    nodes: dict
    kernel: str
    tree: str
    dtb: bytes

    @classmethod
    def parse(cls, raw):
        fw.check_fit(raw)
        total,nodes = fdt(raw)
        config = value(nodes["/configurations"],"default")
        current = nodes["/configurations/"+config]
        kernel = "/images/"+value(current,"kernel")
        tree = "/images/"+value(current,"fdt")
        props = nodes[tree]
        data, _ = payload(raw,total,props)
        codec = value(props,"compression") or "none"
        require(codec in ("none","gzip","lzma"), "设备树压缩格式不支持。")
        if codec=="gzip":
            data=gzip.decompress(data)
        if codec=="lzma":
            data=lzma.decompress(data)
        length,_=fdt(data)
        return cls(raw,total,nodes,kernel,tree,data[:length])


def payload(raw, total, props):
    if "data" in props:
        return props["data"], None
    if "data-position" in props:
        start=fw.be32(props["data-position"],0)
    else:
        start=(total+3)//4*4+fw.be32(props["data-offset"],0)
    return raw[start:start+fw.be32(props["data-size"],0)], start


def serialize_fit(raw, nodes, fixed_size=None):
    _,_,_,_,reserve,version,last,cpu,_,_ = struct.unpack_from(">10I",raw)
    end=reserve
    while end+16<=len(raw) and raw[end:end+16]!=b"\0"*16:
        end+=16
    require(reserve>=40 and end+16<=len(raw), "FIT 内存保留表异常。")
    reservations=raw[reserve:end+16]
    offsets={}
    table=bytearray()
    block=bytearray()
    parents=[]
    for name,props in nodes.items():
        parent=node_parent(name)
        while parents and parents[-1]!=parent:
            block.extend(cell(2))
            parents.pop()
        require((parents[-1] if parents else None)==parent, "FIT 节点顺序异常。")
        block.extend(cell(1)+pad(name.rsplit("/",1)[-1].encode()+b"\0"))
        parents.append(name)
        for prop,data in props.items():
            if prop not in offsets:
                offsets[prop]=len(table)
                table.extend(prop.encode()+b"\0")
            block.extend(cell(3)+cell(len(data))+cell(offsets[prop])+pad(data))
    block.extend(cell(2)*len(parents)+cell(9))
    start=40+len(reservations)
    string_start=start+len(block)
    minimum=string_start+len(table)
    size=fixed_size if fixed_size is not None else (minimum+3)//4*4
    require(size>=minimum, "修改后 FIT 头超出原外置数据边界。")
    header=struct.pack(">10I",0xd00dfeed,size,start,string_start,40,version,last,cpu,len(table),len(block))
    return header+reservations+block+table+b"\0"*(size-minimum)


def node_parent(name):
    return (name.rsplit("/",1)[0] or "/") if name!="/" else None


def replace_tree(fit, dtb):
    if dtb==fit.dtb:
        return fit.raw
    require(not any(any(c.startswith(("signature","cipher")) for c in path.split("/"))
                    for path in fit.nodes), "FIT 含加密或签名节点，修改需使用对应的密钥和构建流程。")
    configs=fit.nodes.get("/configurations",{})
    require(len([p for p in fit.nodes if re.fullmatch(r"/configurations/[^/]+",p)])==1
            and configs.get("default"), "此 FIT 含多个启动配置，暂不支持修改。")
    nodes={p:dict(props) for p,props in fit.nodes.items()}
    props=nodes[fit.tree]
    require(value(props,"type")=="flat_dt", "FIT 设备树镜像类型异常。")
    codec=value(props,"compression") or "none"
    encoded = dtb
    if codec=="gzip":
        encoded=gzip.compress(dtb,mtime=0)
    if codec=="lzma":
        encoded=lzma.compress(dtb,format=lzma.FORMAT_ALONE)
    for path,child in nodes.items():
        if node_parent(path)!=fit.tree:
            continue
        algorithm=value(child,"algo")
        require(path.rsplit("/",1)[-1].startswith("hash") and algorithm in
                ("crc32","sha1","sha256","sha384","sha512"), "FIT 设备树含无法重算的校验。")
        child["value"]=cell(zlib.crc32(encoded)) if algorithm=="crc32" else hashlib.new(algorithm,encoded).digest()
    external={p:payload(fit.raw,fit.total,v) for p,v in nodes.items()
              if re.fullmatch(r"/images/[^/]+",p) and "data" not in v}
    tail=bytearray(fit.raw[fit.total:])
    if fit.tree in external:
        original,start=external[fit.tree]
        require(len(encoded)<=len(original), "新 DTB 超出 FIT 的原外置槽位。可导出 DTB 交由构建系统重新打包。")
        end=start+len(original)
        require(all(p==fit.tree or at>=end or at+len(blob)<=start for p,(blob,at) in external.items()),
                "FIT 的外置镜像相互重叠。")
        tail[start-fit.total:end-fit.total]=encoded+b"\0"*(len(original)-len(encoded))
        props["data-size"]=cell(len(encoded))
    else:
        props["data"]=encoded
    rewritten=serialize_fit(fit.raw,nodes,fit.total if external else None)
    result=rewritten+tail
    checked=Fit.parse(result)
    require(checked.dtb==dtb and checked.nodes==nodes
            and all(p==fit.tree or payload(result,checked.total,nodes[p])[0]==blob
                    for p,(blob,_) in external.items()), "修改后的 FIT 复验失败。")
    return result


def topology(nodes):
    return {p:v for p,v in nodes.items() if PORT.search(p) or MAC.search(p)}


def summary(dtb):
    _,nodes=fdt(dtb)
    root=nodes["/"]
    lines=[value(root,"model"), "compatible   " + ", ".join(strings(root.get("compatible",b"")))]
    for path,props in topology(nodes).items():
        if MAC.search(path):
            label = "MAC " + MAC.search(path)[1]
        else:
            label=value(props,"label") or ("CPU" if "ethernet" in props else "—")
        reg=props.get("reg",b"")
        index=f"reg {fw.be32(reg,0)}  " if len(reg)==4 else ""
        mode=value(props,"phy-mode")
        lines.append(f"{index}{label}" + (f"  [{mode}]" if mode else "")
                     + ("  [禁用]" if value(props,"status")=="disabled" else "") + f"   {path}")
    for path,props in nodes.items():
        if "label" in props and re.search(r"/partition@[^/]+$",path) and len(props.get("reg",b""))==8:
            start,size=struct.unpack(">II",props["reg"])
            lines.append(f"{value(props,'label')}   0x{start:x} + 0x{size:x}")
    return "\n".join(lines)


@dataclass
class BoardImage:
    image: object
    fit: Fit
    nodes: dict
    board: str
    soc: str
    lan: str
    wan: str

    @classmethod
    def from_image(cls, image):
        fit=Fit.parse(image.kernel)
        _,nodes=fdt(fit.dtb)
        board,soc=board_identity(nodes)
        with fw.SquashFsImage.from_bytes(image.root) as fs:
            script=read_file(fs,"/etc/board.d/02_network")
        branch=case_branch(script,board) or ""
        match=re.search(r'^\s*ucidef_set_interfaces_lan_wan\s+(?:"([\w .-]+)"|([\w.-]+))\s+"?([\w.-]+)"?\s*$',branch,re.M)
        return cls(image,fit,nodes,board,soc,(match[1] or match[2]) if match else "",match[3] if match else "")


def soc_family(value):
    """把 mediatek,mt7986a 归一成 mt7986，便于同系列比较。"""
    name = value.split(",", 1)[-1] if value else ""
    return re.sub(r"(?<=\d)[a-z]$", "", name)


def same_soc(left, right):
    if not left or not right:
        return False
    return left == right or soc_family(left) == soc_family(right)


def board_identity(nodes):
    ids=strings(nodes["/"].get("compatible",b""))
    require(ids and BOARD.fullmatch(ids[0]), "设备树 compatible 缺少有效的设备标识。")
    soc=next((x for x in ids[1:] if re.fullmatch(r"mediatek,mt\d+[a-z]?",x)), "")
    if not soc:
        # 原厂 DTS（尤其 NMBM/备份提取的 DTS）根节点经常只写板型，
        # 从子节点 compatible 里推断 SoC 系列。
        for _path, props in nodes.items():
            for name in strings(props.get("compatible", b"")):
                match = re.fullmatch(r"mediatek,(mt\d{4}[a-z]?)(?:-.*)?", name)
                if match:
                    soc = "mediatek," + match.group(1)
                    break
            if soc:
                break
    return ids[0],soc


def read_file(fs, path):
    node=fs.select(path)
    return node.read_text(errors="replace") if node and node.is_file and node.size<=256*1024 else ""


def case_branch(script, board):
    # The platform and board scripts use a board case with optional nested cases.
    lines=iter(script.replace("\\\n","").splitlines())
    for line in lines:
        if re.fullmatch(r'\s*case\s+"?\$board"?\s+in\s*',line):
            break
    else:
        return None
    patterns=None
    body=[]
    depth=0
    for line in lines:
        stripped=line.strip()
        if patterns is None:
            if stripped=="esac":
                break
            if re.fullmatch(r"[\w.,|*? \t+-]+\)",stripped):
                patterns=stripped[:-1].replace(" ","").replace("\t","").split("|")
            continue
        if stripped==";;" and not depth:
            if any(fnmatch.fnmatchcase(board,pattern) for pattern in patterns):
                return "\n".join(body)
            patterns=None
            body=[]
            continue
        if re.match(r"case\s+",stripped):
            depth+=1
        elif stripped=="esac":
            depth-=1
        body.append(line)
    return None


def storage_kind(nodes):
    """识别设备树的存储类型：nand / nor / emmc / unknown。"""
    for path, props in nodes.items():
        if value(props, "label") != "ubi" or len(props.get("reg", b"")) != 8:
            continue
        flash = node_parent(node_parent(path))
        compat = strings(nodes.get(flash, {}).get("compatible", b""))
        if "spi-nand" in compat or "generic,nmbm" in compat or "nmbm" in compat:
            return "nand"
    for _path, props in nodes.items():
        compat = strings(props.get("compatible", b""))
        if any(name in compat for name in ("jedec,spi-nor", "spi-nor", "cfi-flash")):
            return "nor"
    for path, props in nodes.items():
        compat = strings(props.get("compatible", b""))
        if any("mmc" in name for name in compat) and ("mmc@" in path or "card@" in path):
            return "emmc"
    return "unknown"


def nand_capacity(nodes):
    choices=[]
    for path,props in nodes.items():
        if value(props,"label")!="ubi" or len(props.get("reg",b""))!=8:
            continue
        partition=node_parent(path)
        flash=node_parent(partition)
        compat=strings(nodes.get(flash,{}).get("compatible",b""))
        # NMBM（generic,nmbm）是 MediaTek 在 SPI NAND 之上的坏块管理层，
        # 其 partitions 仍属于同一片 SPI NAND，需一并识别。
        if "spi-nand" in compat or "generic,nmbm" in compat or "nmbm" in compat:
            choices.append(struct.unpack(">II",props["reg"])[1])
    require(len(choices)==1 and choices[0]>0,"目标设备树需要一个明确的 SPI NAND UBI 分区。")
    return choices[0]


def storage_nodes(nodes):
    bases={p for p,v in nodes.items() if any(c in strings(v.get("compatible",b"")) for c in ("spi-nand","fixed-partitions"))}
    return {p:v for p,v in nodes.items() if any(p==base or p.startswith(base+"/") for base in bases)}


def interface_map(nodes, lan, wan):
    ports=lan.split()
    require(ports and IFACE.fullmatch(wan) and len(set(ports+[wan]))==len(ports)+1
            and all(IFACE.fullmatch(p) for p in ports), "请填写互不重复的 LAN 和 WAN 接口名称。")
    require(set(ports+[wan])<=interface_names(nodes), "LAN/WAN 包含设备树里未找到的端口标签或独立 MAC。")
    return " ".join(ports),wan


def interface_names(nodes):
    names={value(props,"label") for p,props in topology(nodes).items()
           if PORT.search(p) and "ethernet" not in props and value(props,"status")!="disabled"}
    names.update("eth"+match[1] for p,v in topology(nodes).items()
                 if (match:=MAC.search(p)) and "phy-handle" in v and value(v,"status")!="disabled")
    return names


def require_nand_upgrade(fs, board):
    platform=read_file(fs,"/lib/upgrade/platform.sh")
    function=re.search(r"(?m)^platform_do_upgrade\(\)\s*\{(.*?)^\}",platform,re.S)
    branch=case_branch(function[1],board) if function else None
    require(branch and re.fullmatch(r'\s*(?:CI_(?:UBIPART|KERNPART|ROOTPART)=["\']?(?:ubi|kernel|rootfs)["\']?\s+)*'
                                    r'nand_do_upgrade\s+"\$1"\s*',branch), 
            "无法确认板型使用标准 NAND UBI 升级流程。")
    assignments=dict(re.findall(r"CI_(UBIPART|KERNPART|ROOTPART)=[\"']?(\w+)",branch))
    nand=read_file(fs,"/lib/upgrade/nand.sh")
    for key,expected in (("UBIPART","ubi"),("KERNPART","kernel"),("ROOTPART","rootfs")):
        if key not in assignments:
            require(re.search(rf'(?m)^CI_{key}=["\']?(?:{expected}|\$\{{CI_{key}:-{expected}\}})["\']?\s*$',nand),
                    "无法核对 UBI 分区或卷的默认名称。")
        require(assignments.get(key,expected)==expected,"目标使用不同的 UBI 分区或卷名。")
    require("sysupgrade-${board_name//,/_}/CONTROL" in nand and "nand_do_platform_check" in platform,
            "无法核对升级包目录的识别规则。")
    require(not any(fs.select(p) for p in ("/usr/bin/ucert","/bin/ucert","/usr/sbin/ucert"))
            and not any(re.search(r"\bREQUIRE_IMAGE_SIGNATURE\s*=",read_file(fs,p))
                        for p in ("/sbin/sysupgrade","/lib/upgrade/fwtool.sh","/lib/upgrade/platform.sh")),
            "升级环境可能要求签名，无法确认可接受重建候选。")


def network_files(source, target, board, lan, wan):
    path="/etc/board.d/02_network"
    source_defaults=read_file(source,"/lib/functions/uci-defaults.sh")
    target_defaults=read_file(target,"/lib/functions/uci-defaults.sh")
    compatible=source_defaults==target_defaults
    template=read_file(target if compatible else source,path)
    require(template and re.search(r"(?m)^ucidef_set_interfaces_lan_wan\(\)",source_defaults),
            "源固件缺少可识别的 OpenWrt 网络初始化接口。")
    if not compatible:
        require(case_branch(read_file(target,path),board) is not None,
                "目标板型的网络初始化规则不明确。可先导出 DTS/DTB 供源码编译。")
    changed,n=re.subn(r'(?m)^(\s*)mediatek_setup_interfaces\s+"?\$board"?\s*$',
                     lambda m:f'{m[1]}if [ "$board" = "{board}" ]; then\n'
                     f'\tucidef_set_interfaces_lan_wan "{lan}" "{wan}"\n'
                     '\telse\n\t\tmediatek_setup_interfaces "$board"\n\tfi',template)
    require(n==1,"目标网络脚本的初始化入口不明确。可先导出 DTS/DTB 供编译。")
    files={path.lstrip("/"):(changed.encode(),0o755)}
    for extra in ("/etc/board.d/01_leds","/etc/board.d/03_gpio_switches"):
        script=read_file(target,extra)
        if compatible and script and script!=read_file(source,extra):
            files[extra.lstrip("/")]=(script.encode(),0o755)
    return files


def linux_kernel_series(fs):
    node=fs.select("/lib/modules")
    versions=[n.name for n in node if n.is_dir] if node and node.is_dir else []
    require(len(versions)==1 and re.fullmatch(r"\d+\.\d+\.\d+",versions[0]),
            "无法从根文件系统确认 Linux 内核版本。")
    return tuple(versions[0].split(".")[:2])


def network_safe_config(fs,files,report):
    archive=fs.select("/"+fw.squashcfg.ARCHIVE)
    if not archive or not archive.is_file:
        return
    require(archive.size<=fw.CONFIG_LIMIT,"源固件内置的配置包过大。")
    with tarfile.open(fileobj=io.BytesIO(archive.read_bytes()),mode="r:gz") as source:
        entries={}
        seen=set()
        removed=False
        size=0
        for member in source:
            name=member.name.removeprefix("./")
            require(member.isfile() and re.fullmatch(r"etc/config/[A-Za-z0-9_][A-Za-z0-9_.-]*",name)
                    and name not in seen,"源固件内置的配置包包含无法识别的条目。")
            seen.add(name)
            size+=member.size
            require(size<=fw.CONFIG_LIMIT,"源固件内置的配置包解压后过大。")
            if name=="etc/config/network":
                removed=True
            else:
                entries[name]=(source.extractfile(member).read(),member.mode)
        if removed:
            files[fw.squashcfg.ARCHIVE]=(fw.archive_bytes(entries),0o600)
            report("已从原首启配置包移除旧的 /etc/config/network，避免覆盖新网口映射。")


@dataclass(frozen=True)
class TreeMigration:
    source: BoardImage
    target: BoardImage | None
    dtb: bytes
    lan: str
    wan: str
    custom: bool

    def storage_image(self, nodes):
        if self.target:
            return self.target.image
        image=self.source.image
        board,_=board_identity(nodes)
        return image if board==self.source.board else replace(image,ubi=None)


@dataclass(frozen=True)
class MigrationPlan:
    image: object
    kernel: bytes
    capacity: int
    files: dict
    network_changed: bool
    new_envelope: bool
    layout: object = None
    remove: tuple = ()


def plan_migration(request, root, device, report):
    source, target, dtb = request.source, request.target, request.dtb
    lan,wan,custom=request.lan,request.wan,request.custom
    _,nodes=fdt(dtb)
    board,soc=board_identity(nodes)
    reference=target or source
    matched = same_soc(soc, source.soc) and same_soc(soc, reference.soc)
    if not matched:
        if not custom:
            require(False, "源固件和目标设备树使用不同 MediaTek SoC；请使用“无参考 · 自定义 DTS/DTB”模式。")
        report(f"警告：源固件 SoC {source.soc or '未知'}，目标 DTS SoC {soc or '未知'}；"
               "跨 SoC 只替换设备树，启动兼容性需自行验证。")
    if not custom:
        require(board==reference.board,"设备树板型与所选参考固件不同。可改选「无参考 · 自定义 DTS / DTB」。")
        require(storage_nodes(nodes)==storage_nodes(reference.nodes), "设备树的 NAND、分区或校准位置与参考固件不同。")
    else:
        report("无参考模式：以自定义设备树生成候选包，目标设备的实际存储布局和启动兼容性未独立验证。")
    storage=storage_kind(nodes)
    if storage=="nand":
        capacity=nand_capacity(nodes)
    else:
        if not custom:
            require(False, "目标设备树使用 NOR/eMMC 存储；请使用“无参考 · 自定义 DTS/DTB”模式。")
        capacity=0
        report(f"目标存储为 {storage.upper()}；跨存储模式仅替换设备树，启动兼容性需自行验证。")
    cross=source.board!=board
    network_changed=(cross or topology(nodes)!=topology(source.nodes)
                     or (lan,wan)!=(source.lan,source.wan))
    if network_changed:
        try:
            lan,wan=interface_map(nodes,lan,wan)
        except Exception:
            if not custom:
                raise
            report("自定义 DTS：未找到匹配的 LAN/WAN 端口标签，保留源固件网络配置。")
            network_changed=False
    for img in (source.image,reference.image):
        require(not img.signed or img.optional_signature, "升级包签名策略无法确认，不能生成修改候选。")
        require(not img.original_tar or img.nand_tar, "源或目标升级包包含额外的配置成员。")
        require(img.ubi or img.original_tar, "此操作支持 NAND UBI 备份及 kernel/root 型 sysupgrade TAR。")
    if cross and not custom:
        require(reference.image.original_tar, "跨机型需导入目标的成品 sysupgrade TAR。")
        meta=reference.image.metadata or {}
        devices=meta.get("supported_devices",[])
        version=meta.get("version",{})
        require(isinstance(devices,list) and isinstance(version,dict) and version.get("board")==reference.image.board
                and (board in devices or reference.image.board in devices),
                "目标升级包的设备元数据无法确认。")
    require(not (source.image.kernel[fw.check_fit(source.image.kernel)[3]:]).strip(b"\x00\xff"),
            "源 FIT 末尾含其他数据。")
    from kernel_fit import KernelFit, repack
    layout=None
    wifi_remove=()
    if device and (device.model or device.nand or device.ubi):
        from device_settings import customize_tree
        dtb,layout=customize_tree(device,request.storage_image(nodes),dtb,nodes,report)
        if layout:
            capacity=layout.size
    from wifi_support import repair_wifi_dtb
    dtb, _wifi_repaired = repair_wifi_dtb(dtb, report)
    fit=KernelFit.parse(source.image.kernel)
    kernel=source.image.kernel if dtb==fit.tree(fit.default_tree) else repack(fit,fit.default_tree,dtb)
    require(len(kernel)<=32*1024**2, "重建后的内核 FIT 超出支持大小。")
    with fw.SquashFsImage.from_bytes(root) as sfs, fw.SquashFsImage.from_bytes(reference.image.root) as tfs:
        if storage=="nand":
            try:
                require_nand_upgrade(sfs,board)
                require_nand_upgrade(tfs,board)
            except Exception:
                if not custom:
                    raise
                report("自定义 DTS：源固件缺少可识别的 NAND 升级脚本，跳过检查。")
        else:
            report("跨存储模式：跳过 NAND 升级脚本检查。")
        if cross and not custom:
            require(linux_kernel_series(sfs)==linux_kernel_series(tfs),
                    "源和目标的 Linux 内核主次版本不同。可先导出 DTS/DTB 供源码编译。")
            require(source.image.release.get("DISTRIB_TARGET")==reference.image.release.get("DISTRIB_TARGET")=="mediatek/filogic"
                    and source.image.release.get("DISTRIB_ARCH")==reference.image.release.get("DISTRIB_ARCH")=="aarch64_cortex-a53",
                    "源和目标的 OpenWrt 构建平台不同。")
        files={}
        if network_changed:
            try:
                files=network_files(sfs,tfs,board,lan,wan)
            except Exception:
                if not custom:
                    raise
                report("自定义 DTS：源固件缺少可识别的网络初始化脚本，保留源网络配置。")
                files={}
                network_changed=False
        # A DTS migration can change the SoC.  Re-check the effective CPU and
        # Wi-Fi silicon, but never replace a vendor/closed-source Wi-Fi stack.
        wifi_remove=()
        try:
            from wifi_support import plan_wifi_files
            wifi_files, wifi_remove, wifi_target = plan_wifi_files(
                root, dtb, report=report, release=source.image.release)
            if wifi_files:
                files.update(wifi_files)
            source_cpu = soc_family(source.soc)
            if wifi_target and wifi_target.cpu and source_cpu and wifi_target.cpu != source_cpu:
                report(f"CPU 已由 {source_cpu.upper()} 变更为 {wifi_target.cpu.upper()}；"
                       "已重新检查 Wi-Fi 匹配关系，未替换闭源/原厂 Wi-Fi 固件。")
        except Exception as error:
            report(f"Wi-Fi 检查未完成：{error}")
    report("已检查设备树（存储类型：%s）及源固件。内核及其模块沿用源固件。" % storage)
    image=source.image
    new_envelope=cross or (target is not None and target.image.board!=image.board) or not image.output_suffix()
    if new_envelope:
        canonical=target.image.board if target and target.image.original_tar else board.replace(",","_")
        src_release=image.release
        version={k:src_release.get(v,"") for k,v in {"dist":"DISTRIB_ID","version":"DISTRIB_RELEASE",
                   "revision":"DISTRIB_REVISION","target":"DISTRIB_TARGET"}.items()}
        synthetic = not all(version.values())
        if synthetic:
            if not custom:
                require(False,"源固件版本信息不完整。")
            report("自定义模式：源固件缺少版本信息，使用占位元数据。")
            version={"dist":"OpenWrt","version":"SNAPSHOT","revision":"unknown",
                     "target":"mediatek/filogic"}
        version["board"]=canonical
        original_meta=reference.image.metadata or {}
        metadata={k:v for k,v in original_meta.items() if k not in ("supported_devices","version")}
        metadata.setdefault("metadata_version","1.1")
        metadata.setdefault("compat_version","1.0")
        devices=original_meta.get("supported_devices",[])
        metadata.update(supported_devices=devices if target and board in devices else [board],version=version)
        image=replace(image,board=canonical,metadata=metadata)
        if synthetic:
            image=replace(image,release={"DISTRIB_ID":"OpenWrt","DISTRIB_RELEASE":"SNAPSHOT",
                                         "DISTRIB_REVISION":"unknown","DISTRIB_TARGET":"mediatek/filogic"})
    return MigrationPlan(image,kernel,capacity,files,network_changed,new_envelope,layout,wifi_remove)
