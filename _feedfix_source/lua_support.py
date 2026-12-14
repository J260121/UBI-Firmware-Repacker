"""Detect Lua modules required by newly installed packages and install them."""
from pathlib import Path
import re
import shutil
import tempfile

import opkg_feed
from package_manager import install_ipk, validate_ipk


MODULE_PACKAGES = {
    "url": "lua-neturl",
    "lyaml": "lyaml",
    "cjson": "lua-cjson",
    "lpeg": "lua-lpeg",
}


def _module_file(rootfs, module):
    base = Path(rootfs) / "usr/lib/lua"
    rel = module.replace(".", "/")
    return (base / (rel + ".lua")).is_file() or (base / (rel + ".so")).is_file()


def _package_lua_files(rootfs, packages):
    info = Path(rootfs) / "usr/lib/opkg/info"
    files = []
    for package in packages:
        listing = info / (package + ".list")
        if not listing.is_file():
            continue
        try:
            lines = listing.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            line = line.strip()
            if line.endswith(".lua") and line.startswith("/usr/lib/lua/"):
                path = Path(rootfs) / line.lstrip("/")
                if path.is_file():
                    files.append(path)
    return files


def _required_modules(files):
    modules = set()
    pattern = re.compile(r'require\s*\(?\s*["\']([^"\']+)["\']')
    for path in files:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for module in pattern.findall(text):
            modules.add(module.split(".")[0])
    return modules


def ensure_lua_support(workspace, packages, target_arch, report, cache_dir=None,
                       release="", target="", family=""):
    rootfs = Path(workspace) / "rootfs"
    lua_files = _package_lua_files(rootfs, packages)
    modules = _required_modules(lua_files)
    wanted = []
    for module, package in MODULE_PACKAGES.items():
        if module in modules and not _module_file(rootfs, module):
            wanted.append((module, package))
    if not wanted:
        return []
    arch = target_arch or "aarch64_cortex-a53"
    wanted_names = [package for _module, package in wanted]
    index = {}
    if release:
        # 先用固件同版本软件源；失败时自动切换到兼容的备用软件源。
        for label, feeds, _persist, _base, _version in opkg_feed.fallback_sources(
                arch, release, target, family, ()):
            if all(name in index for name in wanted_names):
                break
            if not opkg_feed.probe_feed(feeds):
                continue
            report(f"尝试软件源：{label}")
            index.update(opkg_feed.load_index([url for _name, url in feeds], arch,
                                              lambda _msg: None, timeout=20, attempts=1))
    if not index:
        index = opkg_feed.load_index([
            f"https://downloads.immortalwrt.org/releases/24.10.4/packages/{arch}/packages",
            f"https://downloads.openwrt.org/releases/24.10.4/packages/{arch}/packages"],
            arch, report)
    installed = []
    for module, package_name in wanted:
        package = index.get(package_name)
        if package is None:
            report(f"未找到 {module} 模块包 {package_name}")
            continue
        report(f"缺少 Lua 模块 {module}，安装 {package_name}")
        if cache_dir is not None:
            folder = Path(cache_dir)
            folder.mkdir(parents=True, exist_ok=True)
            keep = True
        else:
            temp_root = Path(workspace) / ".tmp"
            temp_root.mkdir(parents=True, exist_ok=True)
            folder = Path(tempfile.mkdtemp(prefix="lua-module-", dir=str(temp_root)))
            keep = False
        try:
            paths = opkg_feed.download([package], folder, report)
            for path in paths:
                validate_ipk(path, target_arch, "", report)
                installed.append(install_ipk(workspace, path, report))
        finally:
            if not keep:
                shutil.rmtree(folder, ignore_errors=True)
    return installed
