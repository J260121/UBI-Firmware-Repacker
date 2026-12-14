"""把 kernel FIT 里的设备树导出到工作目录，并在二次打包时自动应用修改。

工作目录结构：
    <workspace>/
        rootfs/                 # 根文件系统（rootfs_workspace 负责）
        kernel/
            kernel.dts          # 可编辑的设备树源码
            kernel.dtb          # 对应二进制（也可直接替换）
            kernel.fit          # 原始 kernel FIT，仅作参考
            kernel-project.json # 原始哈希，用于判断是否被修改
            说明.txt
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import cancel
from ubi import require

FOLDER = "kernel"
DTB = "kernel.dtb"
DTS = "kernel.dts"
FIT = "kernel.fit"
PROJECT = "kernel-project.json"
NOTE = "说明.txt"

README = """这个目录是 kernel FIT 里的设备树。

  kernel.dts   设备树源码，可直接用文本编辑器修改；
  kernel.dtb   对应的二进制；也可以用 dtc 编译好的 DTB 直接替换它；
  kernel.fit   原始 kernel FIT，仅作参考，打包时不会使用；
  kernel-project.json  原始哈希，请勿删除。

二次打包时：
  * kernel.dts 被修改 → 自动用内置 dtc 编译成 DTB 再写回 FIT；
  * 只改了 kernel.dtb → 直接使用该 DTB；
  * 两者都改 → 优先使用 kernel.dts；
  * 未修改 → 内核保持原样。

注意：DTB 不能超过 FIT 里原来的外置槽位；如果提示超出，请精简设备树，
或改用「FIT / FDT 内核…」对话框导出内核后交给构建系统重新打包。
"""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _project(folder: Path) -> dict:
    try:
        value = json.loads((folder / PROJECT).read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def export_kernel(image, destination, report) -> Path | None:
    """解包时导出 kernel.dts/dtb/fit；失败只提示，不影响 rootfs 解包。"""
    from device_tree import Fit, dtc

    try:
        cancel.check()
        fit = Fit.parse(image.kernel)
        dtb = fit.dtb
        text = dtc(dtb, "dtb", "dts").decode("utf-8")
    except Exception as error:
        report(f"内核设备树未导出（{error}），仍可正常打包根文件系统。")
        return None

    folder = Path(destination) / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    (folder / DTB).write_bytes(dtb)
    (folder / DTS).write_text(text, encoding="utf-8", newline="\n")
    (folder / FIT).write_bytes(image.kernel)
    (folder / NOTE).write_text(README, encoding="utf-8")
    (folder / PROJECT).write_text(
        json.dumps({
            "version": 1,
            "dtb_sha256": _sha(dtb),
            "dts_sha256": _sha(text.encode("utf-8")),
            "fit_sha256": _sha(image.kernel),
            "dtb_size": len(dtb),
        }, ensure_ascii=False, indent=2),
        encoding="utf-8")
    report(f"已导出内核设备树：kernel/kernel.dts（{len(dtb)} 字节 DTB）")
    return folder


def apply_kernel(image, workspace, report):
    """二次打包前把 kernel/kernel.dts 或 kernel.dtb 的修改写回 FIT。"""
    folder = Path(workspace) / FOLDER
    if not folder.is_dir():
        return image
    from device_tree import Fit, dtc, replace_tree

    cancel.check()
    fit = Fit.parse(image.kernel)
    original = fit.dtb
    project = _project(folder)
    if project.get("fit_sha256") and project["fit_sha256"] != _sha(image.kernel):
        require(False, "kernel 目录与当前固件不匹配，请重新解包后再修改设备树。")
    new_dtb = None
    source = None

    dts_path, dtb_path = folder / DTS, folder / DTB
    if dts_path.is_file():
        text = dts_path.read_text(encoding="utf-8", errors="replace")
        changed = project.get("dts_sha256") != _sha(text.encode("utf-8"))
        if changed:
            try:
                new_dtb = dtc(text.encode("utf-8"), "dts", "dtb")
            except Exception as error:
                require(False, f"kernel/kernel.dts 编译失败：{error}")
            source = "kernel.dts"
    if new_dtb is None and dtb_path.is_file():
        blob = dtb_path.read_bytes()
        if blob != original:
            new_dtb = blob
            source = "kernel.dtb"
    if new_dtb is None or new_dtb == original:
        return image

    cancel.check()
    try:
        new_fit = replace_tree(fit, new_dtb)
    except Exception as error:
        raise type(error)(f"应用到 kernel FIT 失败：{error}") from error
    checked = Fit.parse(new_fit)
    require(checked.dtb == new_dtb, "kernel FIT 应用后复验失败。")
    report(f"已应用 {source}：内核设备树 {len(original)} -> {len(new_dtb)} 字节")
    # 记录原内核，供“复用原 TAR”路径做源文件校验和容量判断
    return replace(image, kernel=new_fit,
                   original_kernel=image.original_kernel or image.kernel)
