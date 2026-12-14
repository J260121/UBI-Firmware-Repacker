"""Family-specific LuCI repair for newly installed packages only."""
from package_manager import ensure_luci_configs, ensure_luci_menus


def detect_family(release, rootfs=None):
    release = release or {}
    text = (release.get("DISTRIB_ID", "") + " " + release.get("DISTRIB_DESCRIPTION", "")).lower()
    if "immortalwrt" in text:
        return "immortalwrt"
    if "fanchm" in text:
        return "fanchmwrt"
    if "lede" in text:
        return "lede"
    if rootfs:
        from pathlib import Path
        root = Path(rootfs)
        if (root / "www/luci-static/fanchmwrt").is_dir() or \
           (root / "usr/lib/opkg/info/luci-theme-fanchmwrt.list").is_file():
            return "fanchmwrt"
    if "openwrt" in text:
        return "openwrt"
    return "unknown"


def repair_openwrt(rootfs, packages, report):
    created = ensure_luci_configs(rootfs, report, packages)
    created += ensure_luci_menus(rootfs, report, packages)
    return created


def repair_immortalwrt(rootfs, packages, report):
    created = ensure_luci_configs(rootfs, report, packages)
    created += ensure_luci_menus(rootfs, report, packages)
    return created


def repair_lede(rootfs, packages, report):
    # LEDE / old LuCI uses Lua controller menus directly; only ensure config exists.
    return ensure_luci_configs(rootfs, report, packages)


def repair_fanchmwrt(rootfs, packages, report):
    report("FanchmWrt：仅修复本次新安装的软件包")
    created = ensure_luci_configs(rootfs, report, packages, require_guard=False)
    created += ensure_luci_menus(rootfs, report, packages, require_guard=False)
    return created


def repair_for_family(family, rootfs, packages, report):
    packages = set(packages)
    if family == "immortalwrt":
        return repair_immortalwrt(rootfs, packages, report)
    if family == "lede":
        return repair_lede(rootfs, packages, report)
    if family == "fanchmwrt":
        return repair_fanchmwrt(rootfs, packages, report)
    if family == "openwrt":
        return repair_openwrt(rootfs, packages, report)
    return repair_openwrt(rootfs, packages, report)
