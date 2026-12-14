"""Replace a selected device tree in a standalone U-Boot FIT."""
from dataclasses import dataclass
import gzip
import hashlib
import lzma
from math import gcd
import os
from pathlib import Path
import re
import struct
import tempfile
import zlib

from device_tree import DT_LIMIT, cell, dtc, node_parent, payload, serialize_fit, value
from firmware import FIT, FirmwareError, fdt, fit_images, require

FIT_LIMIT = 192 * 1024**2
HASHES = ("crc32", "sha1", "sha256", "sha384", "sha512")


@dataclass
class KernelFit:
    data: bytes
    total: int
    nodes: dict
    images: dict
    trees: tuple
    default_tree: str

    @classmethod
    def parse(cls, data):
        require(len(data)<=FIT_LIMIT,"FIT 超出 192 MiB 支持上限。")
        total,nodes=fdt(data)
        images,end=fit_images(data,total,nodes)
        require(not data[end:].strip(b"\x00\xff"),"FIT 末尾有额外数据，请使用独立内核 FIT。")
        require(any(value(props,"type") in ("kernel","kernel_noload") for props,_ in images.values()),
                "未找到 FIT 内核镜像。")
        trees=tuple(name for name,(props,_) in images.items() if value(props,"type")=="flat_dt")
        require(trees,"未找到 FIT 设备树镜像。")
        config=value(nodes.get("/configurations",{}),"default")
        props=nodes.get("/configurations/"+config,{})
        preferred=value(props,"fdt")
        if preferred not in trees:
            preferred="fdt-1" if "fdt-1" in trees else trees[0]
        return cls(data,total,nodes,images,trees,preferred)

    @classmethod
    def open(cls,path):
        require(path.stat().st_size<=FIT_LIMIT,"FIT 超出 192 MiB 支持上限。")
        return cls.parse(path.read_bytes())

    def tree(self,name):
        props,data=self.images[name]
        codec=value(props,"compression") or "none"
        if codec=="gzip":
            data=zlib.decompressobj(16+zlib.MAX_WBITS).decompress(data,DT_LIMIT+1)
        elif codec=="lzma":
            data=lzma.LZMADecompressor(memlimit=64*1024**2).decompress(data,max_length=DT_LIMIT+1)
        else:
            require(codec=="none","设备树压缩格式不支持。")
        return checked_tree(data)


def checked_tree(data):
    require(len(data)<=DT_LIMIT,"设备树文件过大。")
    size,nodes=fdt(data)
    require(not {"/images","/configurations"}<=nodes.keys(),"请选择 DTB 或原始 FDT 文件。")
    require(not data[size:].strip(b"\x00\xff"),"DTB 末尾有额外数据。")
    return data[:size]


def open_tree(path):
    require(path.stat().st_size<=DT_LIMIT,"设备树文件过大。")
    data=path.read_bytes()
    if data[:4]!=FIT:
        return data.decode("utf-8-sig"),None
    data=checked_tree(data)
    return dtc(data,"dtb","dts").decode("utf-8"),data


def save_file(path,data):
    with tempfile.TemporaryDirectory(prefix=".ubi-fit-",dir=path.parent) as folder:
        staged=Path(folder)/"output"
        staged.write_bytes(data)
        os.replace(staged,path)


def repack(fit,name,dtb,key_path=None,key_name=""):
    require(name in fit.trees,"所选 FIT 设备树节点不存在。")
    dtb=checked_tree(dtb)
    require(not any(p.startswith("/configurations/") and p.rsplit("/",1)[-1].startswith("signature")
                    for p in fit.nodes),"FIT 含启动配置签名，需要使用对应的 U-Boot 构建流程重新签署配置。")
    path="/images/"+name
    nodes={p:dict(v) for p,v in fit.nodes.items()}
    props=nodes[path]
    codec=value(props,"compression") or "none"
    encoded=dtb
    if codec=="gzip":
        encoded=gzip.compress(dtb,mtime=0)
    elif codec=="lzma":
        encoded=lzma.compress(dtb,format=lzma.FORMAT_ALONE)
    else:
        require(codec=="none","设备树压缩格式不支持。")
    signatures=[]
    for child,fields in nodes.items():
        if node_parent(child)!=path:
            continue
        label=child.rsplit("/",1)[-1]
        if label.startswith("signature"):
            signatures.append(fields)
            continue
        algorithm=value(fields,"algo")
        require(label.startswith("hash") and algorithm in HASHES,
                f"设备树子节点 {label} 无法重建。")
        fields["value"]=cell(zlib.crc32(encoded)) if algorithm=="crc32" else hashlib.new(algorithm,encoded).digest()
    if signatures or key_path is not None:
        require(key_path is not None,"此 FDT 已签名，请选择原签名对应的 RSA PEM 私钥。")
        sign_tree(nodes,path,signatures,fit.images[name][1],encoded,key_path,key_name)
    if "data" in props:
        props["data"]=encoded
    else:
        props["data-size"]=cell(len(encoded))
    external={p:payload(fit.data,fit.total,v) for p,v in fit.nodes.items()
              if node_parent(p)=="/images" and "data" not in v}
    if external:
        output=pack_external(fit,nodes,external,path,encoded)
    else:
        output=serialize_fit(fit.data,nodes)+fit.data[fit.total:]
    parsed=KernelFit.parse(output)
    require(parsed.nodes==nodes and parsed.tree(name)==dtb and
            all(parsed.images[n][1]==data for n,(_,data) in fit.images.items() if n!=name),
            "重建后的 FIT 复验失败。")
    return output


def pack_external(fit,nodes,external,path,encoded):
    ordered=sorted((at,at+len(blob)) for blob,at in external.values())
    require(all(left[1]<=right[0] for left,right in zip(ordered,ordered[1:])),
            "FIT 外置数据区域有重叠。")
    alignment=max(4,gcd(65536,*[start for start,_ in ordered]))
    header_size=len(serialize_fit(fit.data,nodes))
    growth=max(0,header_size-fit.total)
    header_growth=(growth+alignment-1)//alignment*alignment
    tail=bytearray(fit.data[fit.total:])
    end=len(fit.data)+1
    shift=0
    if path in external:
        original,start=external[path]
        end=start+len(original)
        growth=max(0,len(encoded)-len(original))
        shift=(growth+alignment-1)//alignment*alignment
        tail[start-fit.total:end-fit.total]=encoded+b"\0"*(len(original)+shift-len(encoded))
    for child,(_,at) in external.items():
        moved=shift if at>=end else 0
        props=nodes[child]
        if "data-position" in props:
            props["data-position"]=cell(at+header_growth+moved)
        else:
            offset=struct.unpack(">I",props["data-offset"])[0]
            props["data-offset"]=cell(offset+moved)
    return serialize_fit(fit.data,nodes,fit.total+header_growth)+tail


def sign_tree(nodes,path,signatures,original,encoded,key_path,key_name):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa

    require(key_path.stat().st_size<=65536,"PEM 私钥文件过大。")
    try:
        key=serialization.load_pem_private_key(key_path.read_bytes(),password=None)
    except (ValueError,TypeError) as error:
        raise FirmwareError("请选择未加密的 RSA PEM 私钥。") from error
    require(isinstance(key,rsa.RSAPrivateKey) and key.key_size in (2048,3072,4096),
            "支持 RSA 2048、3072 或 4096 位 FIT 镜像签名。")
    public=key.public_key()
    if not signatures:
        require(re.fullmatch(r"[A-Za-z0-9_.-]{1,80}",key_name),"请填写 U-Boot 使用的密钥名。")
        signature={"algo":f"sha256,rsa{key.key_size}".encode()+b"\0","key-name-hint":key_name.encode()+b"\0"}
        entries=list(nodes.items())
        index=max(i for i,(p,_) in enumerate(entries) if p==path or p.startswith(path+"/"))
        entries.insert(index+1,(path+"/signature-1",signature))
        nodes.clear()
        nodes.update(entries)
        signatures=[signature]
    algorithms={"sha1":hashes.SHA1,"sha256":hashes.SHA256,"sha384":hashes.SHA384,"sha512":hashes.SHA512}
    for signature in signatures:
        digest,_,algorithm=value(signature,"algo").partition(",")
        require(digest in algorithms and algorithm==f"rsa{key.key_size}"
                and value(signature,"padding") in ("","pkcs-1.5"),
                "FDT 签名算法或填充方式与所选 RSA 密钥不兼容。")
        digest=algorithms[digest]()
        if signature.get("value"):
            try:
                public.verify(signature["value"],original,padding.PKCS1v15(),digest)
            except InvalidSignature as error:
                raise FirmwareError("所选私钥无法验证原 FDT 签名，请选择原签名密钥。") from error
        signature["value"]=key.sign(encoded,padding.PKCS1v15(),digest)
        public.verify(signature["value"],encoded,padding.PKCS1v15(),digest)


def export_kernel(fit,name,dtb,destination,report,*,key_path=None,key_name=""):
    require(destination.suffix.lower() in (".fit",".itb",".bin"),"请选择 .fit、.itb 或 .bin 输出。")
    save_file(destination,repack(fit,name,dtb,key_path,key_name))
    report(f"已复验 {name}、FIT 哈希、数据位置及其他镜像载荷。"+
           (" FDT 的 RSA 签名已通过本地验证。" if key_path else ""))
    return destination
