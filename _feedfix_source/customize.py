"""Generate OpenWrt first-boot settings without editing hardware identity."""
from dataclasses import dataclass
import ipaddress
import re
import shlex

from ubi import require
from squashfs_config import MARKER

BOOT_HOOK = "etc/uci-defaults/zzzz-ubi-repacker-restore"
AP_PASSWORD = re.compile(r"[ -~]{8,63}")
HOSTNAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
ROOT_HASH = re.compile(rb"\$[A-Za-z0-9][A-Za-z0-9.$/,=+-]{10,250}")


@dataclass(frozen=True)
class Options:
    address: str = ""
    mask: str = ""
    wifi_key: str = ""
    ssids: tuple = ()
    hostname: str = ""
    display: str = ""
    banner_mode: str = "keep"
    banner: str = ""
    root_password: bool = False
    trust_scripts: bool = False
    secure_open: bool = False

    def __post_init__(self):
        if self.address or self.mask:
            try:
                interface = ipaddress.IPv4Interface(f"{self.address}/{self.mask or '24'}")
            except ValueError:
                require(False, "请输入有效的 IPv4 地址和子网掩码。")
            require(1 <= interface.network.prefixlen <= 30 and interface.ip not in
                    (interface.network.network_address, interface.network.broadcast_address)
                    and not (interface.ip.is_unspecified or interface.ip.is_multicast or interface.ip.is_loopback),
                    "后台 IP 必须是子网中的可用地址。")
            object.__setattr__(self, "address", str(interface.ip))
            object.__setattr__(self, "mask", str(interface.netmask))
        require(not self.wifi_key or AP_PASSWORD.fullmatch(self.wifi_key),
                "Wi-Fi 密码须为 8–63 个可打印 ASCII 字符。")
        require(not self.ssids or self.wifi_key, "指定 SSID 时请填写 Wi-Fi 密码。")
        require(not self.hostname or HOSTNAME.fullmatch(self.hostname),
                "主机名须为 1–63 位英文字母、数字或中划线，首尾用字母或数字。")
        require(len(self.display) <= 80 and all(c.isprintable() for c in self.display), "固件显示名最长 80 字，不能含控制字符。")
        require(self.banner_mode in ("keep", "custom", "hide"), "无效的 Banner 选项。")
        require(len(self.banner.encode()) <= 8192 and "\0" not in self.banner, "Banner 最长 8 KiB，不能含 NUL。")
        require(not (self.banner_mode == "custom" and not self.banner.strip()), "请输入自定义 Banner，或选择隐藏。")

    def active(self):
        return bool(self.address or self.wifi_key or self.hostname or self.display
                    or self.banner_mode != "keep" or self.root_password)


def root_hash(shadow):
    root = next((line.split(b":")[1] for line in shadow.splitlines()
                 if line.startswith(b"root:") and len(line.split(b":")) >= 9), b"")
    require(ROOT_HASH.fullmatch(root), "备份中没有可迁移的 root 密码哈希。")
    return root.decode("ascii")


def hook(options, *, archive=False, password="", imported_scripts=()):
    lines = ["#!/bin/sh", MARKER.decode().strip()]
    if archive:
        lines += ['archive=/rom/etc/.ubi-repacker-config.tar.gz',
                  '[ -r "$archive" ] || exit 1', 'uci -q commit || exit 1',
                  'tar -xzf "$archive" -C / || exit 1']
    for name in imported_scripts:
        lines.append(f"( . /rom/etc/.ubi-repacker-hooks/{name} ) || exit 1")
    if options.address:
        lines += [
            '[ "$(uci -q get network.lan)" = interface ] || exit 1',
            "uci -q set network.lan.proto=static || exit 1",
            "uci -q delete network.lan.ipaddr || :",
            f"uci -q set network.lan.ipaddr={shlex.quote(options.address)} || exit 1",
            f"uci -q set network.lan.netmask={shlex.quote(options.mask)} || exit 1",
            "uci -q commit network || exit 1",
        ]
    if options.hostname:
        lines += [
            "uci -q get 'system.@system[0]' >/dev/null || uci -q add system system >/dev/null || exit 1",
            f"uci -q set {shlex.quote('system.@system[0].hostname=' + options.hostname)} || exit 1",
            "uci -q commit system || exit 1",
            f"printf '%s' {shlex.quote(options.hostname)} > /proc/sys/kernel/hostname || :",
        ]
    if options.address or options.wifi_key or options.ssids or options.hostname:
        ssid = options.ssids[0] if options.ssids else (options.hostname or "OpenWrt")
        lines += [
            f"ssid={shlex.quote(ssid)}",
            'if ! uci -q get "wireless.@wifi-iface[0]" >/dev/null && [ -x /sbin/wifi ]; then',
            '  /sbin/wifi config || :',
            '  for device in $(uci show wireless | sed -n \'s/^wireless\\.\\([^.]*\\)=wifi-device$/\\1/p\'); do',
            '    uci -q set "wireless.$device.disabled=0" || :',
            '    uci -q add wireless wifi-iface >/dev/null || continue',
            '    section="wireless.@wifi-iface[-1]"',
            '    uci -q set "$section.device=$device" || :',
            '    uci -q set "$section.network=lan" || :',
            '    uci -q set "$section.mode=ap" || :',
            '    uci -q set "$section.ssid=$ssid" || :',
        ]
        if options.wifi_key:
            lines += [
                f"key={shlex.quote(options.wifi_key)}",
                '    uci -q set "$section.encryption=psk2" || :',
                '    uci -q set "$section.key=$key" || :',
            ]
        else:
            lines.append('    uci -q set "$section.encryption=none" || :')
        lines += [
            '  done',
            '  uci -q commit wireless || :',
            'fi',
        ]
    if options.wifi_key:
        lines += [f"key={shlex.quote(options.wifi_key)}"]
        lines += [
            'if ! uci -q get "wireless.@wifi-iface[0]" >/dev/null && [ -x /sbin/wifi ]; then',
            '  /sbin/wifi config || :',
            'fi',
            'index=0', 'changed=0',
            'while uci -q get "wireless.@wifi-iface[$index]" >/dev/null; do',
            '  section="wireless.@wifi-iface[$index]"',
            '  index=$((index + 1))',
            '  [ "$(uci -q get "$section.mode")" = ap ] || continue',
        ]
        if options.ssids:
            names = "|".join(shlex.quote(name) for name in options.ssids)
            lines += ['  case "$(uci -q get "$section.ssid")" in', f"    {names}) ;;",
                      "    *) continue ;;", "  esac"]
        lines += [
            '  case "$(uci -q get "$section.encryption")" in',
            '    psk|psk+*|psk2|psk2+*|psk-mixed|psk-mixed+*|sae|sae+*|sae-mixed|sae-mixed+*) ;;',
        ]
        if options.secure_open:
            lines.append('    none|"") uci -q set "$section.encryption=psk2" || exit 1 ;;')
        lines += ['    *) continue ;;', '  esac']
        lines += ['  uci -q set "$section.key=$key" || exit 1',
                  '  changed=$((changed + 1))', 'done',
                  'if [ "$changed" -gt 0 ]; then uci -q commit wireless || exit 1; else logger -t ubi-repacker "No eligible Wi-Fi AP matched"; fi']
    if password:
        lines += [
            'temporary="$(mktemp /etc/.ubi-shadow.XXXXXX)" || exit 1',
            f"awk -F: -v hash={shlex.quote(password)} " +
            "'BEGIN {OFS=FS} $1==\"root\" {$2=hash; found++} {print} END {if (found!=1) exit 1}' " +
            '/etc/shadow > "$temporary" && chmod 600 "$temporary" && mv -f "$temporary" /etc/shadow || { rm -f "$temporary"; exit 1; }',
        ]
    lines.append("exit 0")
    return ("\n".join(lines) + "\n").encode()


def uci_sections(text):
    sections = []
    for line in text.splitlines():
        try:
            words = shlex.split(line, comments=True)
        except ValueError:
            continue
        if len(words) in (2, 3) and words[0] == "config":
            sections.append((words[1], words[2] if len(words)==3 else "", {}))
        elif len(words) == 3 and words[0] in ("option", "list") and sections:
            sections[-1][2].setdefault(words[1], words[2])
    return sections


def preview_settings(files, display):
    network = uci_sections(files.get("etc/config/network", ""))
    system = uci_sections(files.get("etc/config/system", ""))
    wireless = uci_sections(files.get("etc/config/wireless", ""))
    lan = next((opts for kind,name,opts in network if (kind,name)==("interface","lan")), {})
    sys = next((opts for kind,_,opts in system if kind=="system"), {})
    generator = files.get("bin/config_generate","")
    address, mask = lan.get("ipaddr",""), lan.get("netmask","")
    hostname = sys.get("hostname","")
    generated = []
    if not network:
        # Recognize the explicit default branch, not device-specific branches.
        generator = re.sub(r"[ \t]+", " ", generator)
        matches = re.findall(r'\blan\)\s*ipad=\$\{ipaddr:-"([0-9.]+)"\}', generator)
        if not matches:
            matches = re.findall(r'\*\)\s*ipad=\$\{ipaddr:-"([0-9.]+)"\}', generator)
        masks = re.findall(r'netm=\$\{netmask:-"([0-9.]+)"\}', generator)
        if matches and len(masks)==1:
            address,mask = matches[-1],masks[0]
            generated.append("LAN")
    if not system:
        match = re.search(r"""set system\.@system\[-1\]\.hostname=['"]([A-Za-z0-9-]+)['"]""", generator)
        if match:
            hostname=match[1]
            generated.append("主机名")
    aps = [(opts["ssid"], opts.get("encryption", "none"), opts.get("key", ""))
           for kind,_,opts in wireless if kind=="wifi-iface" and opts.get("mode")=="ap" and opts.get("ssid")]
    if not wireless:
        wifi = "\n".join(content for name,content in files.items() if name.startswith("lib/wifi/"))
        if ".encryption=none" in wifi:
            aps = [(name, "none", "") for name in dict.fromkeys(re.findall(r'^\s*ssid="([^"$]+)"', wifi, re.M))]
            if aps:
                generated.append("Wi-Fi")
            elif re.search(r'^\s*ssid="[^"\n]*\$', wifi, re.M):
                generated.append("Wi-Fi 名称由设备生成")
    if "/" in address:
        try:
            interface = ipaddress.IPv4Interface(address)
        except ValueError:
            pass
        else:
            address,mask=str(interface.ip),str(interface.netmask)
    keys = {key for _,_,key in aps}
    return dict(address=address, mask=mask, hostname=hostname, display=display,
                banner=files.get("etc/banner","").rstrip("\n"), aps=aps,
                wifi_key=next(iter(keys)) if len(keys)==1 and all(enc!="none" for _,enc,_ in aps) else "",
                generated=generated)
