from pathlib import Path

path = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse\_ubi62_source\wifi_support.py")
text = path.read_text(encoding="utf-8")
start = text.index("def ensure_wifi_firmware(")
new = '''def _root_names(root):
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
        match = re.match(r"(mt\\d{4}[a-z]?)", base, re.I)
        if not match:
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


def ensure_wifi_firmware(image, workspace, cache_dir, report, *, nodes=None):
    """Inspect actual rootfs files and repair Wi-Fi firmware if necessary."""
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
'''
path.write_text(text[:start] + new, encoding="utf-8", newline="")
print("patched")
