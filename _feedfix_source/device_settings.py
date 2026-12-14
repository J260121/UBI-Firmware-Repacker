"""Offline changes to the default board label, UBI partition and root login."""
from dataclasses import dataclass
import hashlib
import re
import secrets
import struct

from ubi import require

MIB = 1024**2
KIB = 1024
TR3000_256 = {"cudy,tr3000-256mb-v1", "cudy,tr3000-v1-256mb"}
TR3000 = TR3000_256 | {"cudy,tr3000-v1", "cudy,tr3000-v1-ubootmod"}
PASSWORD_SCRIPT = "etc/uci-defaults/zzzzzz-ubi-repacker-password"
CRYPT_ALPHABET = "./0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
SHA512_GROUPS = (
    (0, 21, 42), (22, 43, 1), (44, 2, 23), (3, 24, 45), (25, 46, 4),
    (47, 5, 26), (6, 27, 48), (28, 49, 7), (50, 8, 29), (9, 30, 51),
    (31, 52, 10), (53, 11, 32), (12, 33, 54), (34, 55, 13), (56, 14, 35),
    (15, 36, 57), (37, 58, 16), (59, 17, 38), (18, 39, 60), (40, 61, 19),
    (62, 20, 41),
)


def encrypted_password(password, salt=None):
    require(1 <= len(password) <= 63 and all(32 <= ord(c) <= 126 for c in password),
            "请输入 1–63 个可打印 ASCII 字符，或明确选择空密码。")
    if salt is None:
        salt = "".join(secrets.choice(CRYPT_ALPHABET) for _ in range(16))
    key, seasoning = password.encode("ascii"), salt.encode("ascii")
    # SHA512-crypt ($6$), using the format's default 5,000 rounds.
    digest = hashlib.sha512(key + seasoning)
    alternate = hashlib.sha512(key + seasoning + key).digest()
    digest.update(alternate[:len(key)])
    length = len(key)
    while length:
        digest.update(alternate if length & 1 else key)
        length >>= 1
    result = digest.digest()
    p_bytes = hashlib.sha512(key * len(key)).digest()[:len(key)]
    s_bytes = hashlib.sha512(seasoning * (16 + result[0])).digest()[:len(seasoning)]
    for round_no in range(5000):
        digest = hashlib.sha512(p_bytes if round_no & 1 else result)
        if round_no % 3:
            digest.update(s_bytes)
        if round_no % 7:
            digest.update(p_bytes)
        digest.update(result if round_no & 1 else p_bytes)
        result = digest.digest()

    def encode(word, size):
        return "".join(CRYPT_ALPHABET[(word >> shift) & 63] for shift in range(0, size * 6, 6))

    encoded = "".join(encode(result[a] << 16 | result[b] << 8 | result[c], 4)
                      for a, b, c in SHA512_GROUPS) + encode(result[63], 2)
    return "$6$" + salt + "$" + encoded


@dataclass(frozen=True)
class DeviceSettings:
    model: str = ""
    nand: int = 0
    ubi: int = 0
    peb: int = 0
    password_hash: str | None = None

    def __post_init__(self):
        require(len(self.model.encode()) <= 160 and all(c.isprintable() for c in self.model),
                "设备型号最多 160 字节，不能含控制字符。")
        require(not self.nand or 0 < self.nand <= 4096 * MIB, "NAND 容量超出支持范围。")
        require(not self.ubi or 0 < self.ubi < 4096 * MIB, "UBI 分区大小超出支持范围。")
        require(not self.peb or self.peb in (64*KIB, 128*KIB, 256*KIB, 512*KIB, MIB), "请选择受支持的擦除块大小。")
        require(not self.password_hash or re.fullmatch(r"\$6\$[./0-9A-Za-z]{16}\$[./0-9A-Za-z]{86}",
                self.password_hash), "登录密码哈希格式无效。")

    def active(self):
        return bool(self.model or self.nand or self.ubi or self.password_hash is not None)


def fixed_ubi(nodes):
    from device_tree import node_parent, value
    from firmware import strings

    candidates = []
    for path, props in nodes.items():
        parent = node_parent(path)
        container = nodes.get(parent, {})
        flash = nodes.get(node_parent(parent), {}) if parent else {}
        compat = strings(props.get("compatible", b""))
        is_ubi = value(props, "label") == "ubi" or any(
            name in ("linux,ubi", "ubi") for name in compat)
        if (is_ubi and "fixed-partitions" in strings(container.get("compatible", b""))
                and any(name in strings(flash.get("compatible", b""))
                        for name in ("spi-nand", "generic,nmbm", "nmbm"))):
            candidates.append((path, parent, container))
    require(len(candidates) == 1, "设备树中需要有且只有一个 SPI NAND 固定 UBI 分区。")
    path, parent, container = candidates[0]
    require(container.get("#address-cells") == container.get("#size-cells") == b"\0\0\0\1",
            "暂未识别此设备树的 NAND 地址或长度编码。")
    partitions = {}
    for name, props in nodes.items():
        if node_parent(name) != parent:
            continue
        reg = props.get("reg", b"")
        require(len(reg) == 8, "存在无法核对的 NAND 分区布局。")
        partitions[name] = struct.unpack(">II", reg)
    return path, partitions


def image_details(image):
    from firmware import fdt
    from kernel_fit import KernelFit

    fit = KernelFit.parse(image.kernel)
    tree = fit.tree(fit.default_tree)
    _, nodes = fdt(tree)
    return fit, tree, nodes


@dataclass(frozen=True)
class UbiLayout:
    start: int
    size: int
    peb: int
    leb: int

    def check_image(self, kernel, root):
        blocks = self.size // self.peb
        reserved = max(9, (blocks * 2 + 99) // 100 + 5)
        needed = (len(kernel) + self.leb - 1) // self.leb
        needed += ((len(root) + 1023) // 1024 * 1024 + self.leb - 1) // self.leb
        require(needed + reserved <= blocks, "内核、根文件系统及预留块超过目标 UBI 分区容量。")


def tr3000_profile(nodes):
    from firmware import strings

    board, *compatible = strings(nodes["/"].get("compatible", b""))
    return board if board in TR3000 and "mediatek,mt7981" in compatible else ""


def suggested_peb(image, nodes):
    if image.ubi:
        return image.ubi.geometry.peb, "源 UBI"
    if tr3000_profile(nodes):
        # OpenWrt and the mt798x 6.6 fork both set BLOCKSIZE := 128k.
        return 128*KIB, "TR3000 设备模板"
    return 0, ""


def target_layout(settings, image, path, partitions, nodes):
    start, current_size = partitions[path]
    geometry = image.ubi.geometry if image.ubi else None
    peb = settings.peb or suggested_peb(image,nodes)[0]
    require(peb, "此升级包无法识别擦除块大小。请在 PEB 下拉框按实际目标 NAND 选择。")
    require(not geometry or geometry.peb == peb, "目标 PEB 与源 UBI 不同，容量修改无法转换 NAND 几何参数。")
    require(start % peb == 0 and (not settings.nand or settings.nand % peb == 0),
            "目标 NAND 容量及 UBI 起点须按擦除块大小对齐。")
    siblings = [(offset, size) for key, (offset, size) in partitions.items() if key != path]
    require(not settings.nand or all(offset + size <= settings.nand for offset, size in siblings),
            "目标 NAND 容量不足以容纳其他固定分区。")
    after = [offset for offset, _ in siblings if offset > start]
    limit = min([settings.nand or (start + current_size), *after])
    auto_limit=limit
    flash=path.rsplit("/",2)[0]
    if (settings.nand and not after and tr3000_profile(nodes) in TR3000_256
            and "mediatek,nmbm" in nodes[flash]):
        # Keep the tail from the stock layout: 256 MiB - (0x5c0000 + 230 MiB).
        auto_limit -= 256*MIB - (0x5c0000 + 230*MIB)
    size = settings.ubi or ((auto_limit-start)//peb*peb if settings.nand else current_size)
    require(0 < size < 2**32 and size % peb == 0 and start + size <= limit,
            "目标 UBI 大小超出 NAND 可用范围、超出原范围或未按擦除块对齐。")
    require(all(offset >= start + size or offset + length <= start for offset, length in siblings),
            "目标 UBI 分区与其他固定分区重叠。")
    return UbiLayout(start, size, peb, geometry.leb if geometry else peb - 16*KIB)


def customize_tree(settings, image, tree, nodes, report):
    from device_tree import serialize_fit

    layout = None
    if not (settings.model or settings.nand or settings.ubi):
        return tree, layout
    original = nodes
    nodes = {name: dict(props) for name, props in original.items()}
    if settings.model:
        nodes["/"]["model"] = settings.model.encode() + b"\0"
    if settings.nand or settings.ubi:
        path, partitions = fixed_ubi(nodes)
        layout = target_layout(settings, image, path, partitions, nodes)
        nodes[path]["reg"] = struct.pack(">II", layout.start, layout.size)
        report(f"UBI 目标范围：0x{layout.start:x} + 0x{layout.size:x}（{layout.size/MIB:g} MiB） · PEB {layout.peb//KIB} KiB")
        if settings.nand:
            flash = path.rsplit("/", 2)[0]
            reg = nodes.get(flash, {}).get("reg", b"")
            if len(reg) == 8:
                base, _size = struct.unpack(">II", reg)
                nodes[flash]["reg"] = struct.pack(">II", base, settings.nand)
                report(f"NAND 总容量：{settings.nand/MIB:g} MiB")
            # Some SPI NAND DTBs only store the chip-select in flash reg; the
            # kernel reads the real chip size, so only the UBI partition is edited.
    return (tree if nodes == original else serialize_fit(tree, nodes)), layout


def prepare_kernel(settings, image, report):
    from firmware import check_fit
    from kernel_fit import repack

    fit, tree, nodes = image_details(image)
    edited, layout = customize_tree(settings,image,tree,nodes,report)
    if edited == tree:
        return image.kernel, layout
    # Only the active DTB is edited. A kernel shared by different DTBs is left for the FIT editor.
    require(len(fit.trees) == 1, "此 FIT 有多个设备树，请使用 FIT / FDT 编辑器选择目标节点。")
    result = repack(fit, fit.default_tree, edited)
    check_fit(result)
    return result, layout


def password_files(root, password_hash):
    from firmware import SquashFsImage
    from shlex import quote

    with SquashFsImage.from_bytes(root) as fs:
        node = fs.select("/etc/shadow")
        require(node and node.is_file and node.size <= 128*KIB, "未找到可修改的标准 OpenWrt /etc/shadow。")
        shadow = node.read_bytes()
    lines = shadow.splitlines(keepends=True)
    matches = [idx for idx, line in enumerate(lines) if line.startswith(b"root:")]
    require(len(matches) == 1, "无法确认 /etc/shadow 中唯一的 root 账户。")
    idx = matches[0]
    account = lines[idx].split(b":", 2)
    require(len(account) == 3 and account[2].count(b":") == 6, "root 账户密码字段格式异常。")
    account[1] = password_hash.encode("ascii")
    lines[idx] = b":".join(account)
    script = (
        '#!/bin/sh\n'
        'umask 077\n'
        'temporary="$(mktemp /etc/.ubi-shadow.XXXXXX)" || exit 1\n'
        f'awk -F: -v hash={quote(password_hash)} '
        '\'BEGIN {OFS=FS} $1=="root" {$2=hash; found++} {print} END {if (found!=1) exit 1}\' '
        '</etc/shadow >"$temporary" && chmod 600 "$temporary" && mv -f "$temporary" /etc/shadow '
        '|| { rm -f "$temporary"; exit 1; }\n'
        'exit 0\n'
    )
    return {"etc/shadow": (b"".join(lines), 0o600), PASSWORD_SCRIPT: (script.encode(), 0o755)}
