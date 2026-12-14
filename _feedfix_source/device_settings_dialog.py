"""Device settings for the currently imported sysupgrade image."""
import re
import tkinter as tk
from tkinter import messagebox, ttk

from device_settings import (DeviceSettings, KIB, MIB, encrypted_password,
                             fixed_ubi, image_details, suggested_peb, target_layout)
from ubi import FirmwareError, require

KEEP = "保留固件原密码"
SET = "设置新密码"
EMPTY = "明确设置空密码"


def inspect(image, _report, *, tree=None):
    try:
        if tree is None:
            _, _, nodes = image_details(image)
        else:
            from firmware import fdt
            _, nodes = fdt(tree)
    except FirmwareError as error:
        return str(error), None, None, "", None
    try:
        path, partitions = fixed_ubi(nodes)
    except FirmwareError as error:
        return "", None, None, str(error), nodes
    return "", path, partitions, "", nodes


def size_value(text, scale, label):
    from decimal import Decimal, InvalidOperation

    text = text.strip()
    if not text:
        return 0
    require(len(text) <= 20 and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?",text), f"{label}请输入有效容量。")
    try:
        number = Decimal(text)
        require(number.is_finite() and 0 < number <= 4096, f"{label}请输入有效容量。")
        size = number * scale
        require(size == int(size), f"{label}不是整数字节。")
        return int(size)
    except InvalidOperation as error:
        raise FirmwareError(f"{label}请输入有效容量。") from error


def show(app, inspected, image=None):
    image, old = image or app.image, app.device_settings
    fit_error, ubi_path, partitions, layout_error, nodes = inspected
    dialog = tk.Toplevel(app.root)
    dialog.title("设备型号 / NAND / Web 登录")
    dialog.transient(app.root)
    form = ttk.Frame(dialog,padding=16)
    form.pack(fill="both",expand=True)
    form.columnconfigure(1,weight=1)
    model = tk.StringVar(value=old.model)
    nand = tk.StringVar(value=f"{old.nand/MIB:.4f}".rstrip("0").rstrip(".") if old.nand else "")
    ubi = tk.StringVar(value=f"{old.ubi/MIB:.4f}".rstrip("0").rstrip(".") if old.ubi else "")
    default_peb, peb_source = suggested_peb(image,nodes) if ubi_path else (0, "")
    peb = tk.StringVar(value=str(old.peb//KIB) if old.peb else "")
    password_mode = tk.StringVar(value=KEEP if old.password_hash is None else SET if old.password_hash else EMPTY)
    new_password, repeat_password = tk.StringVar(), tk.StringVar()

    def label(row,text):
        ttk.Label(form,text=text).grid(row=row,column=0,sticky="w",padx=(0,10),pady=4)

    def entry(row,variable, *, mask=""):
        widget=ttk.Entry(form,textvariable=variable,width=42,show=mask)
        widget.grid(row=row,column=1,sticky="ew",pady=4)
        return widget

    def note(row,text):
        ttk.Label(form,text=text,wraplength=460,justify="left").grid(row=row,column=0,columnspan=2,sticky="w",pady=(2,6))

    label(0,"后台显示型号")
    model_entry=entry(0,model)
    note(1,fit_error or f"源型号：{image.model}。更换实际板型请使用「DTS / 迁移」。")
    label(2,"目标 NAND 容量（MiB）")
    nand_entry=ttk.Combobox(form,textvariable=nand,values=("128","256","512","1024"))
    nand_entry.grid(row=2,column=1,sticky="ew",pady=4)
    label(3,"目标 UBI 大小（MiB）")
    ubi_entry=entry(3,ubi)
    label(4,"擦除块 PEB（KiB）")
    auto_peb = f"自动 · {default_peb//KIB} KiB" if default_peb else ""
    if not old.peb:
        peb.set(auto_peb)
    peb_entry=ttk.Combobox(form,textvariable=peb,values=tuple(filter(None,(auto_peb,"64","128","256","512","1024"))))
    peb_entry.grid(row=4,column=1,sticky="ew",pady=4)
    if fit_error or layout_error:
        for widget in (nand_entry,ubi_entry,peb_entry):
            widget.state(("disabled",))
        if fit_error:
            model_entry.state(("disabled",))
        if layout_error:
            note(5,layout_error)
    else:
        start,current_size=partitions[ubi_path]
        source_geometry=f"自动 PEB {default_peb//KIB} KiB（{peb_source}）。" if default_peb else "请选择目标设备的 PEB。"
        note(5,f"源 UBI 起点 0x{start:x}，大小 {current_size/MIB:g} MiB。{source_geometry}\n"
               "只填 NAND 容量时，按分区边界和已知的尾部预留空间计算 UBI 大小。")

    label(6,"Web 后台 root 登录")
    mode_box=ttk.Combobox(form,textvariable=password_mode,values=(KEEP,SET,EMPTY),state="readonly")
    mode_box.grid(row=6,column=1,sticky="ew",pady=4)
    label(7,"新密码")
    password_entry=entry(7,new_password,mask="*")
    label(8,"确认密码")
    repeat_entry=entry(8,repeat_password,mask="*")
    note(9,"LuCI 使用系统 root 账户。空密码会降低访问保护。新密码仅以哈希写入固件。")
    if old.password_hash:
        note(10,"已设置新密码。两栏留空时沿用本次已设置的密码。")

    def sync_password(_event=None):
        for widget in (password_entry,repeat_entry):
            widget.state(("!disabled",) if password_mode.get()==SET else ("disabled",))

    def apply():
        try:
            mode = password_mode.get()
            value = None
            if mode == SET:
                require(new_password.get()==repeat_password.get(),"两次输入的密码不同。")
                value = encrypted_password(new_password.get()) if new_password.get() else old.password_hash
                require(value,"请输入新密码，或明确选择空密码。")
            elif mode == EMPTY:
                value = ""
            requested_model=model.get().strip()
            settings=DeviceSettings(requested_model if requested_model!=image.model else "",
                size_value(nand.get(),MIB,"NAND"),size_value(ubi.get(),MIB,"UBI"),
                0 if peb.get()==auto_peb else size_value(peb.get(),KIB,"PEB"),value)
            layout = None
            if settings.nand or settings.ubi:
                require(ubi_path,layout_error or fit_error)
                layout=target_layout(settings,image,ubi_path,partitions,nodes)
        except FirmwareError as error:
            messagebox.showerror("设备与登录",str(error),parent=dialog)
            return
        app.device_settings=settings
        app.sync_controls()
        if layout:
            app.status.set(f"已应用：UBI 0x{layout.start:x} + {layout.size/MIB:g} MiB")
        else:
            app.status.set("已应用设备与登录设置" if settings.active() else "已清除设备与登录设置")
        dialog.destroy()

    mode_box.bind("<<ComboboxSelected>>",sync_password)
    sync_password()
    ttk.Button(form,text="应用",command=apply).grid(row=11,column=1,sticky="e",pady=(6,0))
    dialog.grab_set()
