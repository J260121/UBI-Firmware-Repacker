"""Detect the CPU/Wi-Fi silicon and repair firmware blobs to match the SoC.

The repacker may be used to move an OpenWrt root filesystem onto a device
tree for a different MediaTek SoC.  In that case the kernel/DTB is changed
but the Wi-Fi firmware files in the root filesystem still belong to the
source SoC.  This module detects the *effective* CPU and Wi-Fi hardware from
the new device tree (falling back to the kernel/release information), installs
the matching MediaTek firmware package, and removes stale firmware files.

The public helpers are intentionally side-effect free until explicitly asked
to download/install:

* ``detect_cpu`` / ``detect_soc``
* ``detect_wifi``
* ``ensure_wifi_firmware`` (workspace based, used while importing)
* ``plan_wifi_files`` (rootfs bytes based, used while migrating a DTS)
"""
from dataclasses import dataclass
from pathlib import Path
import io
import re
import shutil
import tarfile
import tempfile
import urllib.parse

from netutil import open_url
import opkg_feed
from package_manager import ar_members


SOC_FIRMWARE = {
    "mt7981": "kmod-mt7981-firmware",
    "mt7986": "kmod-mt7986-firmware",
    "mt7988": "kmod-mt7988-firmware",
    "mt7996": "kmod-mt7996-firmware",
    "mt7915": "kmod-mt7915-firmware",
    "mt7916": "kmod-mt7915-firmware",
    "mt7622": "kmod-mt7622-firmware",
    "mt7603": "kmod-mt7603-firmware",
    "mt7615": "kmod-mt7615-firmware",
}

# Integrated Wi-Fi lives in the SoC; PCIe cards are separate silicon.
CPU_PRIORITY = ("mt7988", "mt7986", "mt7981", "mt7622", "mt7629", "mt7623", "mt7621", "mt7620")
WIFI_PRIORITY = ("mt7996", "mt7916", "mt7915", "mt7615", "mt7603", "mt7988", "mt7986", "mt7981", "mt7622")
BUILTIN_WIFI = {"mt7981", "mt7986", "mt7988", "mt7622"}
WIFI_RE = re.compile(r"mediatek,(mt\d{4}[a-z]?)(?:[-_](?:wmac|wifi|e|consys))?")
SOC_RE = re.compile(r"mediatek,(mt\d{4}[a-z]?)")


def _family(value):
    """Normalise mt7986a/mt7986 to mt7986 for comparisons and filenames."""
    match = SOC_RE.search(value or "") or re.search(r"(mt\d{4}[a-z]?)", value or "")
    if not match:
        return ""
    return re.sub(r"(?<=\d)[a-z]$", "", match.group(1))


def _family_from_strings(values, *, wifi=False):
    for value in values:
        name = value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)
        match = SOC_RE.search(name)
        if not match:
            continue
        soc = match.group(1)
        if wifi:
            if re.search(r"[-_](?:wmac|wifi|e|pcie)$", name) or "wifi" in name.lower():
                return soc
            continue
        # Root compatible entries are usually "board,cpu"; ignore obvious
        # Wi-Fi/PCIe compatible strings when looking for the CPU.
        if re.search(r"[-_](?:wmac|wifi|e|pcie)$", name):
            continue
        return soc
    return ""


def _nodes_from_kernel(kernel):
    if not kernel:
        return None
    try:
        from firmware import fdt
        from device_tree import Fit
        fit = Fit.parse(kernel)
        _, nodes = fdt(fit.dtb)
        return nodes
    except Exception:
        return None


def _release_cpu(release):
    target = ((release or {}).get("DISTRIB_TARGET", "") or "").lower()
    match = re.search(r"mediatek/(mt\d{4}[a-z]?)\b", target)
    if match:
        return match.group(1)
    for key in ("DISTRIB_DESCRIPTION", "DISTRIB_ID"):
        match = SOC_RE.search((release or {}).get(key, "") or "")
        if match:
            return match.group(1)
    return ""


def _kernel_strings_cpu(kernel):
    text = kernel or b""
    for soc in CPU_PRIORITY:
        if text.count(soc.encode()):
            return soc
    return ""


def detect_cpu(nodes=None, kernel=None, release=None):
    """Return the effective MediaTek CPU family (e.g. ``mt7981``).

    The DTS is authoritative.  Root ``compatible`` is checked first, then
    non-Wi-Fi child compatibles, then the kernel/release fallback.  This is
    important after a DTS migration: the old kernel string must not win over
    the newly applied DTS.
    """
    if nodes:
        root = nodes.get("/", {})
        from firmware import strings
        soc = _family_from_strings(strings(root.get("compatible", b"")))
        if soc:
            return _family(soc)

        # Prefer SoC/CPU nodes, but never mistake a Wi-Fi/PCIe child for the CPU.
        candidates = []
        for path, props in nodes.items():
            lower = path.lower()
            if any(token in lower for token in ("wifi", "wmac", "wlan", "pcie", "bt")):
                continue
            for value in strings(props.get("compatible", b"")):
                value_text = value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)
                match = SOC_RE.search(value_text)
                if not match:
                    continue
                name = match.group(1)
                if re.search(r"[-_](?:wmac|wifi|e|pcie)$", value_text):
                    continue
                candidates.append((path, name))
        if candidates:
            # Vendor DTS trees often reuse MT7986 compatible strings for
            # shared USB/MMC/PCIe blocks even on an MT7981.  Count the
            # occurrences and give SoC-core blocks (clock, pinctrl, ethernet,
            # consys) extra weight instead of trusting one child node.
            counts = {}
            core = {}
            for path, name in candidates:
                family = _family(name)
                if not family:
                    continue
                counts[family] = counts.get(family, 0) + 1
                if any(token in path.lower() for token in
                       ("topckgen", "infracfg", "apmixedsys", "pinctrl", "ethsys",
                        "ethernet", "consys", "thermal", "pwm", "snfi")):
                    core[family] = core.get(family, 0) + 1
            if counts:
                def rank(item):
                    family, count = item
                    priority = CPU_PRIORITY.index(family) if family in CPU_PRIORITY else 99
                    return (count + 2 * core.get(family, 0), -priority)
                return max(counts.items(), key=rank)[0]
            return _family(candidates[0][1])

        # Last DTS resort: any MediaTek SoC string, even from a Wi-Fi node.
        all_values = []
        for props in nodes.values():
            all_values.extend(strings(props.get("compatible", b"")))
        soc = _family_from_strings(all_values)
        if soc:
            return _family(soc)

    if kernel:
        from_nodes = _nodes_from_kernel(kernel)
        if from_nodes:
            soc = detect_cpu(nodes=from_nodes)
            if soc:
                return soc
        soc = _kernel_strings_cpu(kernel)
        if soc:
            return soc

    return _release_cpu(release)


def detect_soc(image):
    """Backward-compatible entry point: detect the CPU of an Image object."""
    return detect_cpu(kernel=getattr(image, "kernel", b""), release=getattr(image, "release", {}))


def detect_wifi(nodes=None, kernel=None, cpu=None):
    """Return a de-duplicated tuple of Wi-Fi silicon families in the DTS."""
    if nodes is None and kernel:
        nodes = _nodes_from_kernel(kernel)
    found = []
    if nodes:
        for path, props in nodes.items():
            lower = path.lower()
            is_wifi_path = any(token in lower for token in ("wifi", "wmac", "wlan", "pcie", "consys"))
            from firmware import strings
            for value in strings(props.get("compatible", b"")):
                text = value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)
                match = WIFI_RE.search(text)
                if not match:
                    continue
                name = _family(match.group(1))
                # A PCIe controller node (mediatek,mt7986-pcie) is the SoC's
                # bridge, not the Wi-Fi endpoint; never install its firmware.
                if "pcie" in lower and not re.search(r"[-_](?:wmac|wifi|e|consys)$", text):
                    continue
                if name == cpu and "pcie" in lower:
                    continue
                if is_wifi_path or re.search(r"[-_](?:wmac|wifi|e|consys)$", text):
                    if name not in found:
                        found.append(name)
    if not found and cpu:
        # A built-in Wi-Fi SoC may omit a dedicated DT node in vendor trees.
        if cpu in BUILTIN_WIFI:
            found.append(cpu)
    return tuple(sorted(found, key=lambda x: (WIFI_PRIORITY.index(x) if x in WIFI_PRIORITY else 99, x)))


@dataclass(frozen=True)
class WifiTarget:
    cpu: str
    wifi: tuple
    packages: tuple
    prefixes: tuple


def targets_for(nodes=None, kernel=None, release=None):
    cpu = detect_cpu(nodes=nodes, kernel=kernel, release=release)
    wifi = detect_wifi(nodes=nodes, kernel=kernel, cpu=cpu)
    packages = []
    prefixes = []
    for item in wifi:
        package = SOC_FIRMWARE.get(item)
        if package and package not in packages:
            packages.append(package)
            prefixes.append(item)
    if not packages and cpu in SOC_FIRMWARE:
        packages.append(SOC_FIRMWARE[cpu])
        prefixes.append(cpu)
    return WifiTarget(cpu, wifi, tuple(packages), tuple(prefixes))


def wifi_entries(nodes):
    """Return ``(path, model, builtin)`` entries for DTS Wi-Fi nodes."""
    from firmware import strings
    entries = []
    for path, props in nodes.items():
        lower = path.lower()
        for value in strings(props.get("compatible", b"")):
            text = value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)
            match = WIFI_RE.search(text)
            if not match:
                continue
            model = _family(match.group(1))
            suffix = re.search(r"[-_](wmac|wifi|e|consys)$", text)
            if not suffix and not any(token in lower for token in ("wifi", "wmac", "consys")):
                continue
            builtin = (any(token in lower for token in ("wifi@", "wmac@", "consys"))
                       or bool(suffix and suffix.group(1) in ("wmac", "wifi", "consys")))
            if "pcie" in lower and not suffix:
                continue
            entries.append((path, model, builtin))
    return entries


def _driver_from_names(names):
    lower = {name.replace("\\", "/").lstrip("./") for name in names}
    closed_markers = (
        "etc/modules.d/mt_wifi",
        "etc/init.d/wapp",
        "etc/wireless/mediatek",
    )
    closed = [marker for marker in closed_markers
              if marker in lower or any(name.startswith(marker + "/") for name in lower)]
    closed += [name for name in lower if name.rsplit("/", 1)[-1] in
               ("mt_wifi.ko", "mt7915_mt_wifi.ko", "mtk_warp.ko", "mtk_warp_proxy.ko",
                "mt_wfsys_reset.ko")]
    open_markers = (
        "etc/modules.d/mt7915e",
        "etc/modules.d/mt7981e",
        "etc/modules.d/mt7996e",
        "etc/hotplug.d/firmware/11-mt76-caldata",
    )
    opened = [marker for marker in open_markers if marker in lower]
    opened += [name for name in lower
               if name.endswith(".ko") and name.rsplit("/", 1)[-1].startswith(
                   ("mt76", "mt7915e", "mt7981", "mt7996e", "mt7615e"))]
    if closed:
        return "closed", closed[0]
    if opened:
        return "open", opened[0]
    return "unknown", ""


def detect_wifi_driver(root):
    """Return ``(open|closed|unknown, evidence)`` for a rootfs Path or SquashFS bytes."""
    try:
        if isinstance(root, (bytes, bytearray)):
            from firmware import SquashFsImage
            with SquashFsImage.from_bytes(bytes(root)) as fs:
                base = fs.select("/")
                names = []
                def walk(node, prefix=""):
                    if node is None:
                        return
                    for child in node:
                        rel = (prefix + "/" + child.name).lstrip("/")
                        if child.is_dir:
                            walk(child, rel)
                        else:
                            names.append(rel)
                walk(base)
            return _driver_from_names(names)
        base = Path(root)
        if not base.is_dir():
            return "unknown", ""
        names = []
        for path in base.rglob("*"):
            try:
                if path.is_file() or path.is_symlink():
                    names.append(path.relative_to(base).as_posix())
            except OSError:
                continue
        return _driver_from_names(names)
    except Exception:
        return "unknown", ""


def wifi_driver_label(value):
    return {"closed": "闭源", "open": "开源"}.get(value, "未知")


def repair_wifi_dtb(dtb, report=print):
    """Replace only a mismatched built-in Wi-Fi node.

    Rules:
    * CPU 7986 + Wi-Fi 7981  -> must replace the built-in node to 7986.
    * CPU 7986 + Wi-Fi 7986  -> already matches; keep the closed-source/vendor
      driver untouched.
    * PCIe Wi-Fi (7915/7916/7996/...) is separate silicon and is never forced.

    The replacement is byte-for-byte length preserving, so the DTB layout is
    untouched.  No open-source package is installed here.
    """
    if strip_mode():
        return dtb, False
    from firmware import fdt
    try:
        _, nodes = fdt(dtb)
    except Exception as error:
        report(f"Wi-Fi 检查跳过：无法读取 DTS（{error}）。")
        return dtb, False
    cpu = detect_cpu(nodes=nodes)
    entries = wifi_entries(nodes)
    if not entries:
        report(f"Wi-Fi 硬件检查：CPU {cpu.upper() if cpu else '未知'}；DTS 未标注 Wi-Fi。")
        return dtb, False
    result = dtb
    changed = False
    seen = set()
    for path, model, builtin in entries:
        key = (model, builtin)
        if key in seen:
            continue
        seen.add(key)
        if not builtin:
            report(f"Wi-Fi 检查：{path} 为外置/PCIe Wi-Fi {model.upper()}，不替换。")
            continue
        if not cpu or cpu not in BUILTIN_WIFI:
            report(f"Wi-Fi 检查：{path} 的 CPU 型号未知，保留原厂 Wi-Fi {model.upper()}。")
            continue
        if model == cpu:
            report(f"Wi-Fi 检查：内置 Wi-Fi {model.upper()} 与 CPU {cpu.upper()} 一致，"
                   "保留闭源/原厂驱动，不替换。")
            continue
        for suffix in ("-wmac", "-wifi", "-consys"):
            source = f"mediatek,{model}{suffix}".encode()
            target = f"mediatek,{cpu}{suffix}".encode()
            if len(source) != len(target) or source not in result:
                continue
            result = result.replace(source, target)
            changed = True
        report(f"Wi-Fi 不匹配：CPU {cpu.upper()}，内置 Wi-Fi {model.upper()}；"
               f"已替换为 {cpu.upper()}（保留闭源/原厂驱动实现）。")
    if changed:
        try:
            _, check = fdt(result)
        except Exception as error:
            report(f"Wi-Fi DTS 替换后校验失败，保留原设备树：{error}")
            return dtb, False
        # Re-check and report the resulting match.
        _, new_nodes = fdt(result)
        new_cpu = detect_cpu(nodes=new_nodes)
        new_wifi = detect_wifi(nodes=new_nodes, cpu=new_cpu)
        report(f"Wi-Fi 替换后：CPU {new_cpu.upper() if new_cpu else '未知'}；"
               f"Wi-Fi {', '.join(item.upper() for item in new_wifi) or '未标注'}。")
    return result, changed


def _firmware_dir(rootfs):
    return Path(rootfs) / "lib/firmware/mediatek"


def _firmware_names(prefix):
    return (prefix + "_wa.bin", prefix + "_wm.bin", prefix + "_rom_patch.bin",
            prefix + "_eeprom.bin", prefix + "_patch.bin")


def _expected_exists(rootfs, prefix):
    folder = _firmware_dir(rootfs)
    return any((folder / name).is_file() for name in _firmware_names(prefix))


def _remove_conflicting(rootfs, keep):
    removed = 0
    folder = _firmware_dir(rootfs)
    if not folder.is_dir():
        return 0
    for soc in SOC_FIRMWARE:
        if soc in keep:
            continue
        for suffix in ("_wa.bin", "_wm.bin", "_rom_patch.bin", "_eeprom.bin", "_patch.bin"):
            path = folder / (soc + suffix)
            if path.is_file():
                path.unlink()
                removed += 1
    return removed


def _feeds(release, target, arch, base="https://downloads.openwrt.org"):
    release = release or "24.10.4"
    base = base.rstrip("/")
    feeds = []
    if target:
        if release == "SNAPSHOT":
            feeds += [
                f"{base}/snapshots/targets/{target}/packages/",
                f"{base}/snapshots/targets/{target}/kmods/",
            ]
        else:
            feeds += [
                f"{base}/releases/{release}/targets/{target}/packages/",
                f"{base}/releases/{release}/targets/{target}/kmods/",
            ]
    feeds += [
        f"{base}/releases/{release}/packages/{arch}/base/",
        f"{base}/releases/{release}/packages/{arch}/packages/",
    ]
    return feeds


def _kmod_index(release, target, arch, package_name, report):
    # 1) Target feeds (kernel modules are normally here).
    for feed in _feeds(release, target, arch):
        try:
            index = opkg_feed.load_index([feed], arch, lambda _msg: None, timeout=12)
        except Exception:
            continue
        if package_name in index:
            report(f"已找到 Wi-Fi 固件包 {package_name}（{feed}）")
            return index[package_name]
    # 1b) 原站不可用时自动更换备用软件源（同版本、同架构、同目录结构）。
    for host in opkg_feed.MIRROR_HOSTS["openwrt"]:
        if host.rstrip("/") == "https://downloads.openwrt.org":
            continue
        if not opkg_feed.probe_feed([("probe", _feeds(release, target, arch, host)[0])]):
            continue
        for feed in _feeds(release, target, arch, host):
            try:
                index = opkg_feed.load_index([feed], arch, lambda _msg: None,
                                             timeout=12, attempts=1)
            except Exception:
                continue
            if package_name in index:
                report(f"已找到 Wi-Fi 固件包 {package_name}（备用软件源 {host}）")
                return index[package_name]
    # 2) Some releases keep kernel modules under a versioned kmods folder.
    if target:
        base = f"https://downloads.openwrt.org/releases/{release}/targets/{target}/kmods/"
        try:
            with open_url(base, timeout=30) as response:
                page = response.read().decode("utf-8", "replace")
        except Exception:
            return None
        for folder in re.findall(r'href="([^"]+/)"', page):
            if not re.match(r"^\d+\.\d+", folder):
                continue
            try:
                index = opkg_feed.load_index([urllib.parse.urljoin(base, folder)], arch, lambda _msg: None, timeout=12)
            except Exception:
                continue
            if package_name in index:
                report(f"已找到 Wi-Fi 固件包 {package_name}（{folder}）")
                return index[package_name]
    return None


def _install_files(rootfs, ipk, prefixes, report):
    members = ar_members(Path(ipk).read_bytes())
    data_name = next((name for name in members if name.startswith("data.tar")), None)
    if data_name is None:
        raise ValueError("Wi-Fi 固件包缺少 data.tar")
    written = 0
    with tarfile.open(fileobj=io.BytesIO(members[data_name]), mode="r:*") as tar:
        for member in tar.getmembers():
            name = member.name.lstrip("./")
            if not member.isfile():
                continue
            if not name.startswith("lib/firmware/mediatek/"):
                continue
            base = name.rsplit("/", 1)[-1]
            if not any(base.startswith(prefix) for prefix in prefixes):
                continue
            target = Path(rootfs) / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(member) as source:
                target.write_bytes(source.read())
            written += 1
    report(f"已写入 {written} 个 {', '.join(p.upper() for p in prefixes)} Wi-Fi 固件文件")
    return written


def _root_names(root):
    """Return relative file names for a rootfs Path or SquashFS image bytes."""
    if isinstance(root, (bytes, bytearray)):
        from firmware import SquashFsImage
        names = []
        with SquashFsImage.from_bytes(bytes(root)) as fs:
            def walk(node, prefix=""):
                if node is None:
                    return
                for child in node:
                    rel = (prefix + "/" + child.name).lstrip("/")
                    if child.is_dir:
                        walk(child, rel)
                    else:
                        names.append(rel)
            walk(fs.select("/"))
        return names
    base = Path(root)
    if not base.is_dir():
        return []
    names = []
    for item in base.rglob("*"):
        try:
            if item.is_file() or item.is_symlink():
                names.append(item.relative_to(base).as_posix())
        except OSError:
            continue
    return names


def _actual_wifi(names):
    """Map actual Wi-Fi firmware model -> file names in the root filesystem."""
    result = {}
    for name in names:
        lower = name.lower()
        if not lower.startswith("lib/firmware/"):
            continue
        base = name.rsplit("/", 1)[-1]
        match = re.match(r"(mt\d{4}[a-z]?)", base, re.I)
        if not match:
            continue
        # Do not treat Bluetooth/other MTK firmware as Wi-Fi firmware.
        if not re.search(r"(_wa|_wm|_rom_patch|_eeprom|_wo|_patch|eeprom)", base, re.I):
            continue
        model = _family(match.group(1))
        if not model:
            continue
        result.setdefault(model, []).append(name)
    return result


def _package_firmware_files(ipk, model):
    """Extract only firmware blobs for ``model`` from a downloaded ipk."""
    members = ar_members(Path(ipk).read_bytes())
    data_name = next((name for name in members if name.startswith("data.tar")), None)
    if not data_name:
        return {}
    files = {}
    with tarfile.open(fileobj=io.BytesIO(members[data_name]), mode="r:*") as tar:
        for member in tar.getmembers():
            name = member.name.lstrip("./")
            if not member.isfile() or not name.startswith("lib/firmware/mediatek/"):
                continue
            base = name.rsplit("/", 1)[-1]
            if not base.lower().startswith(model):
                continue
            with tar.extractfile(member) as source:
                files[name] = (source.read(), 0o644)
    return files


def _wifi_repair_plan(root, nodes, release, cache_dir, report):
    driver, evidence = detect_wifi_driver(root)
    report(f"Wi-Fi 驱动类型：{wifi_driver_label(driver)}"
           + (f"（依据：{evidence}）" if evidence else "（未检测到 mt76/mt_wifi 特征）"))
    cpu = detect_cpu(nodes=nodes or {}, release=release or {})
    if not cpu:
        report("Wi-Fi 修复跳过：无法确定 CPU 型号。")
        return {}, (), None
    names = _root_names(root)
    actual = _actual_wifi(names)
    if actual:
        report("Wi-Fi 实际文件：" + "、".join(
            f"{model.upper()}（{len(paths)} 个）" for model, paths in sorted(actual.items())))
    else:
        report("Wi-Fi 实际文件：未发现 lib/firmware 下的 MediaTek Wi-Fi 固件。")

    dts_wifi = detect_wifi(nodes=nodes or {}, cpu=cpu)
    dts_builtin = [item for item in dts_wifi if item in BUILTIN_WIFI]
    actual_builtin = [model for model in actual if model in BUILTIN_WIFI]
    external = [model for model in actual if model not in BUILTIN_WIFI]
    if external:
        report("外置/PCIe Wi-Fi 文件保留：" + "、".join(model.upper() for model in external))

    expected = cpu if (cpu in BUILTIN_WIFI and (dts_builtin or actual_builtin)) else ""
    if not expected:
        report("Wi-Fi 修复跳过：未发现需要修复的内置 Wi-Fi。")
        return {}, (), None

    bad = [model for model in actual_builtin if model != expected]
    have = expected in actual_builtin
    if have and not bad:
        report(f"Wi-Fi 实际文件与 CPU {expected.upper()} 匹配，保持闭源/原厂实现。")
        return {}, (), None

    package_name = SOC_FIRMWARE.get(expected)
    if not package_name:
        report(f"Wi-Fi 修复失败：没有 {expected.upper()} 固件包映射。")
        return {}, (), None
    release_name = (release or {}).get("DISTRIB_RELEASE", "24.10.4")
    target = (release or {}).get("DISTRIB_TARGET", "mediatek/filogic")
    arch = (release or {}).get("DISTRIB_ARCH", "aarch64_cortex-a53")
    report(f"Wi-Fi 实际文件缺失/不兼容：期望 {expected.upper()}，"
           f"实际 {', '.join(model.upper() for model in actual_builtin) or '无'}；开始修复。")
    package = _kmod_index(release_name, target, arch, package_name, report)
    if package is None:
        report(f"Wi-Fi 修复失败：框架 {release_name}/{target}/{arch} 找不到 {package_name}。")
        return {}, (), None
    cache = Path(cache_dir) if cache_dir else Path(tempfile.gettempdir()) / "ubi-wifi-cache"
    cache.mkdir(parents=True, exist_ok=True)
    paths = opkg_feed.download([package], cache, report)
    if not paths:
        return {}, (), None
    files = _package_firmware_files(paths[0], expected)
    if not files:
        report(f"Wi-Fi 修复失败：{package_name} 中没有 {expected.upper()} 固件文件。")
        return {}, (), None
    remove = []
    for model in bad:
        remove.extend(actual.get(model, []))
    report(f"Wi-Fi 修复：写入 {len(files)} 个 {expected.upper()} 固件文件，"
           f"移除 {len(remove)} 个不匹配的固件文件；驱动/闭源模块保持原样。")
    return files, tuple(remove), None


MODE = "repair"


def set_mode(value):
    """Select the Wi-Fi handling mode: ``repair`` (default) or ``strip``."""
    global MODE
    MODE = "strip" if str(value or "").strip().lower() == "strip" else "repair"


def strip_mode():
    return MODE == "strip"


WIFI_MODULE_RE = re.compile(
    r"(?:^|/)(?:cfg80211|mac80211|mt76[a-z0-9_-]*|mt79\d\d[a-z0-9_-]*"
    r"|mt_wifi[a-z0-9_-]*|mtwifi[a-z0-9_-]*|mtk_wifi[a-z0-9_-]*)\.ko$", re.I)
WIFI_FIRMWARE_RE = re.compile(
    r"^(?:mt76\d+|mt79\d\d[a-z0-9_-]*|mt797\d[a-z0-9_-]*|MT79\d\d[a-z0-9_-]*"
    r"|WIFI_RAM_CODE|mt798\d[a-z0-9_-]*|\d{4}_WACPU|regulatory\.db)", re.I)
WIFI_PACKAGE_RE = re.compile(
    r"^(?:kmod-(?:cfg80211|mac80211|mt76.*|mt79\d\d.*|mt_wifi.*|mtwifi.*|mtk_wifi.*)"
    r"|(?:mt76|mt79)\d\d.*firmware.*"
    r"|wpad.*|hostapd.*|wireless-(?:regdb|tools)"
    r"|wifi-dats|mtwifi-cfg|luci-app-mtwifi-cfg|luci-i18n-mtwifi-cfg.*)$", re.I)


def _drop(path, report, removed):
    """Delete a file, symlink or directory and remember that it was removed."""
    path = Path(path)
    try:
        if path.is_dir() and not path.is_symlink():
            count = sum(1 for item in path.rglob("*") if item.is_file() or item.is_symlink())
            shutil.rmtree(path)
            removed.extend([str(path)] * max(1, count))
        elif path.exists() or path.is_symlink():
            path.unlink()
            removed.append(str(path))
    except OSError as error:
        report(f"删除 Wi-Fi 文件失败：{path}（{error}）")


def strip_wifi(workspace, report=print):
    """Remove Wi-Fi drivers, firmware blobs and wireless configuration.

    Runs on the unpacked workspace (rootfs folder).  Returns True when anything
    was removed.  Opkg packages that only exist for Wi-Fi are uninstalled so the
    package database stays consistent; leftover files are deleted as well.
    """
    workspace = Path(workspace)
    root = workspace / "rootfs"
    if not (root / "etc").is_dir() and not (root / "lib").is_dir():
        report("工作目录中没有可处理的 rootfs。")
        return False
    removed = []
    try:
        from package_manager import parse_status, read_status, uninstall
        _, text = read_status(workspace)
        names = []
        for row in parse_status(text):
            name = row.get("Package", "")
            if name and WIFI_PACKAGE_RE.match(name):
                names.append(name)
        if names:
            uninstall(workspace, names, report)
            shown = "、".join(sorted(names)[:12]) + ("…" if len(names) > 12 else "")
            report(f"已卸载 Wi-Fi 软件包 {len(names)} 个：{shown}")
            removed.append("packages")
    except Exception as error:
        report(f"卸载 Wi-Fi 软件包失败，改为直接删除文件：{error}")
    for module_dir in root.glob("lib/modules/*"):
        if not module_dir.is_dir():
            continue
        for path in module_dir.glob("*.ko"):
            if WIFI_MODULE_RE.search(path.name):
                _drop(path, report, removed)
    for folder in (root / "lib/firmware", root / "lib/firmware/mediatek"):
        if not folder.is_dir():
            continue
        for path in folder.iterdir():
            if path.is_file() and WIFI_FIRMWARE_RE.match(path.name):
                _drop(path, report, removed)
    for path in (root / "etc/config").glob("wireless*"):
        _drop(path, report, removed)
    if (root / "etc/wireless").exists():
        _drop(root / "etc/wireless", report, removed)
    for path in (root / "etc/modules.d").glob("*"):
        if path.is_file() and WIFI_MODULE_RE.match(path.name + ".ko"):
            _drop(path, report, removed)
    for pattern in ("etc/rc.d/*wpad*", "etc/init.d/wpad", "etc/capabilities/wpad.json",
                    "etc/hotplug.d/firmware/11-mt76-caldata",
                    "etc/hotplug.d/net/10-mtwifi-detect",
                    "lib/upgrade/keep.d/wpad*", "usr/share/acl.d/wpad_acl.json"):
        for path in root.glob(pattern):
            _drop(path, report, removed)
    if (root / "etc/hotplug.d/ieee80211").exists():
        _drop(root / "etc/hotplug.d/ieee80211", report, removed)
    if removed:
        report(f"已剔除 Wi-Fi：处理 {len(removed)} 项驱动模块、固件文件和无线配置。")
    else:
        report("未发现需要剔除的 Wi-Fi 驱动或配置。")
    return bool(removed)


def ensure_wifi_firmware(image, workspace, cache_dir, report, *, nodes=None):
    """Inspect actual rootfs files and repair Wi-Fi firmware if necessary."""
    if strip_mode():
        return False
    if nodes is None:
        nodes = _nodes_from_kernel(getattr(image, "kernel", b""))
    rootfs = Path(workspace) / "rootfs"
    files, remove, _target = _wifi_repair_plan(
        rootfs, nodes, getattr(image, "release", {}), cache_dir, report)
    changed = False
    for name, (data, mode) in (files or {}).items():
        target = rootfs / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        changed = True
    for name in remove or ():
        path = rootfs / name
        try:
            if path.is_file():
                path.unlink()
                changed = True
        except OSError:
            pass
    return changed


def plan_wifi_files(root, dtb=None, cache_dir=None, report=print, release=None, *, nodes=None):
    """Inspect actual files and return ``(files, remove, target)`` for rebuilding."""
    if strip_mode():
        report("已选择剔除 Wi-Fi：跳过 Wi-Fi 固件修复。")
        return {}, (), None
    from firmware import fdt
    if nodes is None:
        nodes = None
        if dtb:
            try:
                _, nodes = fdt(dtb)
            except Exception as error:
                report(f"Wi-Fi 修复跳过：无法读取 DTS（{error}）。")
                return {}, (), None
    return _wifi_repair_plan(root, nodes, release or {}, cache_dir, report)
