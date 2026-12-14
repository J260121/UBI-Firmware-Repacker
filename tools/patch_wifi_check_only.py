from pathlib import Path

path = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse\_ubi62_source\wifi_support.py")
text = path.read_text(encoding="utf-8")

start = text.index("def repair_wifi_dtb(")
end = text.index("def _firmware_dir(", start)
repair = '''def repair_wifi_dtb(dtb, report=print):
    """Check only: never rewrite a closed-source/vendor Wi-Fi node."""
    from firmware import fdt
    try:
        _, nodes = fdt(dtb)
    except Exception as error:
        report(f"Wi-Fi 检查跳过：无法读取 DTS（{error}）。")
        return dtb, False
    cpu = detect_cpu(nodes=nodes)
    wifi = detect_wifi(nodes=nodes, cpu=cpu)
    report(f"Wi-Fi 硬件检查：CPU {cpu.upper() if cpu else '未知'}；"
           f"Wi-Fi {', '.join(item.upper() for item in wifi) or '未标注'}；"
           "仅检查，不转换/替换闭源或原厂 Wi-Fi 固件。")
    if cpu and wifi and all(item == cpu for item in wifi):
        report("内置 Wi-Fi 与 CPU 型号一致。")
    elif wifi:
        report("警告：Wi-Fi 节点与 CPU 型号不完全一致；保留原厂/闭源实现，不强制转换。")
    return dtb, False


'''
text = text[:start] + repair + text[end:]

start = text.index("def ensure_wifi_firmware(")
end = text.index("def plan_wifi_files(", start)
check = '''def ensure_wifi_firmware(image, workspace, cache_dir, report, *, nodes=None):
    """Check Wi-Fi/CPU matching without installing or deleting any firmware."""
    if nodes is None:
        nodes = _nodes_from_kernel(getattr(image, "kernel", b""))
    target = targets_for(nodes=nodes, kernel=getattr(image, "kernel", b""),
                         release=getattr(image, "release", {}))
    if not target.cpu and not target.wifi:
        return False
    rootfs = Path(workspace) / "rootfs"
    folder = _firmware_dir(rootfs)
    existing = []
    if folder.is_dir():
        existing = [path.name for path in folder.rglob("*") if path.is_file()]
    report(f"Wi-Fi 硬件检查：CPU {target.cpu.upper() if target.cpu else '未知'}；"
           f"DTS Wi-Fi {', '.join(p.upper() for p in target.wifi) or '未标注'}；"
           "仅检查匹配关系，不安装、不删除、不强制转换为开源固件。")
    for prefix in target.prefixes:
        matched = any(name.startswith(prefix) for name in existing)
        if matched:
            report(f"Wi-Fi 固件检查：已存在 {prefix.upper()} 固件，保留原厂/闭源实现。")
        else:
            report(f"Wi-Fi 固件检查：未发现 {prefix.upper()} 固件；"
                   "可能是闭源/内置实现，保持原样，不自动替换。")
    return False


'''
text = text[:start] + check + text[end:]

start = text.index("def plan_wifi_files(")
end = len(text)
plan = '''def plan_wifi_files(root, dtb, cache_dir=None, report=print, release=None):
    """Check only; a DTS migration must not install or remove Wi-Fi files."""
    from firmware import fdt
    nodes = None
    if dtb:
        try:
            _, nodes = fdt(dtb)
        except Exception as error:
            report(f"Wi-Fi 检查跳过：无法读取目标 DTS（{error}）。")
            return {}, (), None
    target = targets_for(nodes=nodes, release=release or {})
    if not target.cpu and not target.wifi:
        report("Wi-Fi 检查跳过：DTS 中未找到 MediaTek CPU/Wi-Fi 信息。")
        return {}, (), target
    report(f"Wi-Fi 硬件检查：目标 CPU {target.cpu.upper() if target.cpu else '未知'}；"
           f"Wi-Fi {', '.join(p.upper() for p in target.wifi) or '未标注'}；"
           "仅检查，不安装、不删除、不转换闭源固件。")
    return {}, (), target
'''
text = text[:start] + plan
path.write_text(text, encoding="utf-8", newline="")
print("wifi check-only patched")
