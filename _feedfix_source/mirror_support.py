"""ImmortalWrt/OpenWrt mirror and feed auto-detection for the repacker."""
from dataclasses import dataclass
from pathlib import Path
import json
import re

from netutil import open_url
import opkg_feed


#: 兼容旧导入；实际镜像列表集中在 opkg_feed.MIRROR_HOSTS。
MIRRORS = opkg_feed.MIRROR_HOSTS["immortalwrt"]


@dataclass
class Feed:
    name: str
    url: str


@dataclass
class Mirror:
    base: str
    format: str
    release: str
    target: str
    arch: str
    feeds: tuple
    packages: dict


def series(release):
    match = re.match(r"(\d+)\.(\d+)", release or "")
    return f"{match.group(1)}.{match.group(2)}" if match else "24.10"


def detect_format(release, path):
    if path is not None:
        base = Path(path)
        if (base / "etc/apk/repositories.d/distfeeds.list").is_file():
            return "apk"
        if (base / "etc/opkg/distfeeds.conf").is_file():
            return "opkg"
    match = re.match(r"(\d+)\.(\d+)", release or "")
    if match and (int(match.group(1)), int(match.group(2))) >= (25, 12):
        return "apk"
    return "opkg"


def family_of(release, rootfs=None):
    """Identify ImmortalWrt/OpenWrt (and LEDE/FanchmWrt variants) from release data."""
    if isinstance(release, dict):
        text = " ".join(str(release.get(key, "")) for key in
                        ("DISTRIB_ID", "DISTRIB_DESCRIPTION")).lower()
    else:
        text = str(release or "").lower()
    if rootfs is not None:
        base = Path(rootfs)
        for name in ("etc/openwrt_release", "etc/os-release", "etc/immortalwrt_release"):
            try:
                text += " " + (base / name).read_text(encoding="utf-8", errors="replace").lower()
            except OSError:
                continue
    if "immortalwrt" in text or "fanchm" in text:
        return "immortalwrt"
    if "openwrt" in text or "lede" in text:
        return "openwrt"
    return ""


def _kernel_prefix(kernel):
    match = re.match(r"(\d+\.\d+(?:\.\d+)?)", kernel or "")
    return match.group(1) if match else ""


def _kmods_url(base, release, target, kernel, snapshot=False):
    if not target:
        return None
    if snapshot:
        root = f"{base}/snapshots/targets/{target}/kmods/"
    else:
        root = f"{base}/releases/{release}/targets/{target}/kmods/"
    try:
        with open_url(root, timeout=8, attempts=1) as response:
            page = response.read().decode("utf-8", "replace")
    except Exception:
        return None
    names = re.findall(r'href="([^"/]+)/"', page)
    names = [name for name in names if name not in ("..", ".")]
    if not names:
        return None
    prefix = _kernel_prefix(kernel)
    chosen = next((name for name in names if prefix and name.startswith(prefix)), names[0])
    return root + chosen


def _feeds(base, release, target, arch, fmt, family, kernel=""):
    base = base.rstrip("/")
    names = (("base", "packages", "luci") if fmt == "apk"
             else ("base", "luci", "packages", "routing", "telephony"))
    feeds = []
    if not release or release == "SNAPSHOT":
        for name in names:
            feeds.append(Feed(f"{family}_{name}", f"{base}/snapshots/packages/{arch}/{name}"))
        if target:
            feeds.append(Feed(f"{family}_target", f"{base}/snapshots/targets/{target}/packages"))
            kmods = _kmods_url(base, "SNAPSHOT", target, kernel, snapshot=True)
            if kmods:
                feeds.append(Feed(f"{family}_kmods", kmods))
        return tuple(feeds)
    if family == "immortalwrt":
        ser = series(release)
        for name in names:
            feeds.append(Feed(f"immortalwrt_{name}",
                              f"{base}/releases/packages-{ser}/{arch}/{name}"))
        if target:
            feeds.append(Feed("immortalwrt_target",
                              f"{base}/releases/{release}/targets/{target}/packages"))
            kmods = _kmods_url(base, release, target, kernel)
            if kmods:
                feeds.append(Feed("immortalwrt_kmods", kmods))
    else:
        for name in names:
            feeds.append(Feed(f"openwrt_{name}",
                              f"{base}/releases/{release}/packages/{arch}/{name}"))
        if target:
            feeds.append(Feed("openwrt_target",
                              f"{base}/releases/{release}/targets/{target}/packages"))
            kmods = _kmods_url(base, release, target, kernel)
            if kmods:
                feeds.append(Feed("openwrt_kmods", kmods))
    return tuple(feeds)


def _load_apk_index(feeds, arch, report):
    packages = {}
    for feed in feeds:
        url = feed.url.rstrip("/") + "/index.json"
        try:
            with open_url(url, timeout=25, attempts=2) as response:
                data = json.loads(response.read().decode("utf-8"))
        except Exception:
            continue
        entries = data.get("packages") if isinstance(data, dict) else None
        if not isinstance(entries, dict):
            continue
        for name, version in entries.items():
            if isinstance(version, str):
                packages[name] = {"Package": name, "Version": version,
                                  "Architecture": arch, "Feed": feed.url}
        report(f"已加载 APK 软件源：{feed.url}")
    return packages


def _probe(feed, fmt):
    suffix = "/index.json" if fmt == "apk" else "/Packages.gz"
    try:
        with open_url(feed.url.rstrip("/") + suffix, timeout=8, attempts=1) as response:
            response.read(4)
        return True
    except Exception:
        return False


def _normalize_family(value):
    value = (value or "").lower()
    if value in ("immortalwrt", "fanchmwrt"):
        return "immortalwrt"
    if value in ("openwrt", "lede"):
        return "openwrt"
    return ""


def resolve(release, target, arch, rootfs=None, report=print, family="", kernel=""):
    """Find a working package source, mirroring all currently supported versions.

    The same upstream paths are tried on every known mirror first; OpenWrt and
    ImmortalWrt layouts (opkg and apk) are both supported so old and new
    firmware releases keep working.
    """
    fmt = detect_format(release, rootfs)
    detected = family_of(release, rootfs) or _normalize_family(family)
    families = [detected] if detected else []
    for name in ("immortalwrt", "openwrt"):
        if name not in families:
            families.append(name)
    errors = []
    for name in families:
        for base in opkg_feed.MIRROR_HOSTS[name]:
            feeds = _feeds(base, release, target, arch, fmt, name, kernel)
            if not feeds or not _probe(feeds[0], fmt):
                errors.append(f"{base} 不可访问")
                continue
            try:
                if fmt == "apk":
                    packages = _load_apk_index(feeds, arch, lambda _msg: None)
                else:
                    index = opkg_feed.load_index([feed.url for feed in feeds], arch,
                                                 lambda _msg: None, timeout=25, attempts=2)
                    packages = {package_name: {"Package": package_name,
                                               "Version": package.version,
                                               "Architecture": package.architecture,
                                               "Feed": package.feed,
                                               "Filename": package.filename}
                                for package_name, package in index.items()}
            except Exception as error:
                errors.append(str(error))
                continue
            if packages:
                release_label = series(release) if release and release != "SNAPSHOT" else (release or "SNAPSHOT")
                report(f"软件源：{base}（{fmt.upper()}，{release_label}，{arch}）")
                return Mirror(base, fmt, release or "", target or "", arch, feeds, packages)
    report("软件源加载失败：" + ("；".join(errors[-3:]) or "无可用镜像"))
    name = families[0]
    return Mirror("", fmt, release or "", target or "", arch,
                  _feeds(opkg_feed.MIRROR_HOSTS[name][0], release, target, arch, fmt, name, kernel),
                  {})


def feed_config(mirror):
    if mirror.format == "apk":
        return "".join(feed.url.rstrip("/") + "\n" for feed in mirror.feeds)
    return "".join(f"src/gz {feed.name} {feed.url}\n" for feed in mirror.feeds)


def ensure_kmods(mirror, release, target, kernel):
    """Append the target-specific kmods feed when it is missing."""
    if not mirror.base or not target:
        return mirror
    if any("/kmods/" in feed.url or feed.name.endswith("_kmods") for feed in mirror.feeds):
        return mirror
    url = _kmods_url(mirror.base, release, target, kernel,
                     snapshot=(release == "SNAPSHOT"))
    if url:
        family = "openwrt" if "openwrt" in mirror.base.lower() else "immortalwrt"
        mirror.feeds = tuple(mirror.feeds) + (Feed(f"{family}_kmods", url),)
    return mirror


def feed_path(mirror):
    return ("etc/apk/repositories.d/distfeeds.list" if mirror.format == "apk"
            else "etc/opkg/distfeeds.conf")


def write_feed(workdir, mirror, report=print):
    """Write the selected mirror into the unpacked rootfs."""
    if not mirror.base:
        return False
    root = Path(workdir) / "rootfs"
    target = root / feed_path(mirror)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = feed_config(mirror)
    target.write_text(text, encoding="utf-8", newline="\n")
    hook = root / "etc/uci-defaults/zzzzzz-immortalwrt-source"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(
        "#!/bin/sh\n"
        "mkdir -p /etc/opkg /etc/apk/repositories.d\n"
        f"cat > /{feed_path(mirror)} <<'EOF'\n{text}EOF\n"
        "exit 0\n", encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    report(f"已更新软件源配置：/{feed_path(mirror)}")
    return True
