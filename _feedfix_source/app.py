"""Single-window Windows firmware repacker."""
from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
import threading
import os
import re
import hashlib
import shutil
import struct
import sys
import tarfile
import tempfile
import time
import traceback
import urllib.request

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from device_settings import DeviceSettings
from settings_preset import Preset, last_preset_path
from netutil import open_url
import cancel

APP = "sfsk"


def _bytes_text(value):
    value=float(value or 0)
    for unit in ("B","KiB","MiB","GiB"):
        if value<1024 or unit=="GiB":
            return f"{int(value)} {unit}" if unit=="B" else f"{value:.1f} {unit}"
        value/=1024
    return f"{value:.1f} GiB"


class DownloadTracker:
    """Aggregate progress of several download stages into one total."""
    def __init__(self,emit):
        self.emit=emit
        self.stages={}
        self.order=[]
        self.started=None
        self.lock=threading.Lock()

    def update(self,stage,phase,done,total,speed,files_done,files_total,current):
        with self.lock:
            if self.started is None:
                self.started=time.monotonic()
            if stage not in self.stages:
                self.order.append(stage)
            self.stages[stage]=(phase,int(done or 0),int(total or 0),
                                int(files_done or 0),int(files_total or 0))
            overall_done=sum(item[1] for item in self.stages.values())
            overall_total=sum(max(item[1],item[2]) for item in self.stages.values())
            overall_files=sum(item[3] for item in self.stages.values())
            overall_file_total=sum(item[4] for item in self.stages.values())
            elapsed=max(0.1,time.monotonic()-self.started)
            payload=(overall_done,overall_total,overall_done/elapsed,
                     overall_files,overall_file_total,phase,current)
        self.emit(payload)

FORMATS = [("固件、UBI 或备份", "*.bin *.ubi *.img *.itb *.tar *.zip"), ("所有文件", "*.*")]
CONFIG_FORMATS = [("OpenWrt 配置备份", "*.tar.gz *.tgz"), ("所有文件", "*.*")]
PRESET_FORMATS = [("自定义设置预设", "*.json")]


def application_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


APP_DIR = application_dir()
WORK_DIR = APP_DIR / "工作目录"
PACKAGE_CACHE = APP_DIR / "安装包缓存"
try:
    WORK_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    WORK_DIR = Path(tempfile.gettempdir()) / "UBI-Firmware-Repacker-work"
    WORK_DIR.mkdir(parents=True, exist_ok=True)
LOG = Path(tempfile.gettempdir()) / "UBI-Firmware-Repacker.log"


def startup_failure(error):
    try:
        with LOG.open("a",encoding="utf-8") as file:
            file.write(traceback.format_exc()+"\n")
    except OSError:
        pass
    if os.name=="nt":
        from ctypes import windll
        windll.user32.MessageBoxW(None,f"{error}\n\n日志：{LOG}",APP,0x10)


class Application:
    def __init__(self,root):
        self.root=root
        self.image=None
        self.source=None
        self.stack=ExitStack()
        self.queue=Queue()
        self.running=False
        self.generation=0
        self.callback=None
        self.backup=None
        self.test=None
        self.options=None
        self.filename=""
        self.device_settings=DeviceSettings()
        self.migration=None
        self.preset_path=last_preset_path()
        self.fit_editor=None
        self.dts_editor=None
        self.synced_tree=None
        self.package_root=None
        self.installed_packages=[]
        self.available_packages={}
        self.package_list_loaded=False
        self.mirror=None
        self.package_format=""
        self.package_workspace=None
        self.work_dir=None
        self.package_modified=False
        self.force_export=False
        self.firmware_family="unknown"
        self.target_arch=""
        self.target_kernel=""
        self.file_text=tk.StringVar(value="请选择 BIN、UBI、ITB、TAR 或 ZIP")
        self.device_text=tk.StringVar(value="等待导入")
        self.target_text=tk.StringVar(value="等待识别平台")
        self.status=tk.StringVar(value="就绪")
        self.keep=tk.BooleanVar(value=False)
        self.config_text=tk.StringVar()
        self.wifi_mode=tk.StringVar(value="repair")
        self.storage=""
        self.storage_key=None
        self.device_base=""
        self.target_nand_mb=0
        root.title("sfsk")
        root.minsize(820,600)
        w=min(1040,root.winfo_screenwidth()-54)
        h=min(780,root.winfo_screenheight()-70)
        root.geometry(f"{w}x{h}+{max(10,(root.winfo_screenwidth()-w)//2)}+{max(10,(root.winfo_screenheight()-h)//2)}")
        root.protocol("WM_DELETE_WINDOW",self.close)
        root.report_callback_exception=self.callback_exception
        root.columnconfigure(0,weight=1)
        root.rowconfigure(2,weight=3)
        root.rowconfigure(3,weight=1)

        style=ttk.Style(root)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        style.configure("Heading.TLabel",font=("Microsoft YaHei UI",18,"bold"),foreground="#153853")
        style.configure("Detail.TLabel",font=("Microsoft YaHei UI",10),foreground="#255775")
        style.configure("TButton",padding=(12,6),font=("Microsoft YaHei UI",9))
        style.configure("Action.TButton",padding=(12,6),font=("Microsoft YaHei UI",9))

        source=ttk.LabelFrame(root,text="源固件",padding=(10,6))
        source.grid(row=0,column=0,sticky="ew",padx=20,pady=(10,8))
        source.columnconfigure(0,weight=1)
        ttk.Entry(source,textvariable=self.file_text,state="readonly").grid(row=0,column=0,sticky="ew",padx=(0,9))
        self.pick=ttk.Button(source,text="导入固件…",command=self.pick_image,style="Action.TButton")
        self.pick.grid(row=0,column=1)
        ttk.Label(source,textvariable=self.device_text,style="Detail.TLabel",wraplength=900,
                  justify="left").grid(row=1,column=0,columnspan=2,sticky="w",pady=(7,1))

        config=ttk.LabelFrame(root,text="导出设置",padding=(10,6))
        config.grid(row=1,column=0,sticky="ew",padx=20,pady=(0,8))
        config.columnconfigure(0,weight=1)
        actions=ttk.Frame(config)
        actions.grid(row=0,column=0,sticky="ew")
        self.fit_button=ttk.Button(actions,text="FIT / FDT 内核…",command=self.open_kernel_fit)
        self.settings_button=ttk.Button(actions,text="设置…",command=self.open_settings_hub)
        wifi_box=ttk.Frame(actions)
        self.wifi_repair_button=ttk.Radiobutton(wifi_box,text="修复wifi",variable=self.wifi_mode,
                                                value="repair",command=self.apply_wifi_mode)
        self.wifi_strip_button=ttk.Radiobutton(wifi_box,text="剔除wifi",variable=self.wifi_mode,
                                               value="strip",command=self.apply_wifi_mode)
        self.wifi_repair_button.pack(side="left",padx=(0,14),expand=True)
        self.wifi_strip_button.pack(side="left",expand=True)
        for column,widget in enumerate((self.fit_button,wifi_box,self.settings_button)):
            actions.columnconfigure(column,weight=1)
            widget.grid(row=0,column=column,sticky="ew",padx=(0,6) if column<2 else 0)
        self.custom_button=self.settings_button

        tabs=ttk.Notebook(root)
        tabs.grid(row=2,column=0,sticky="nsew",padx=20,pady=(0,6))
        volumes=ttk.Frame(tabs,padding=6)
        packages=ttk.Frame(tabs,padding=6)
        tabs.add(volumes,text="UBI 卷")
        tabs.add(packages,text="安装包")
        self.tabs,self.packages_tab=tabs,packages
        volumes.rowconfigure(0,weight=1)
        volumes.columnconfigure(0,weight=1)
        self.volumes=ttk.Treeview(volumes,columns=("id","name","type","mapped"),show="headings",height=2,selectmode="browse")
        volume_widths=(("id","ID",46,0.10),("name","卷名",220,0.45),("type","内容",100,0.18),("mapped","已映射",120,0.27))
        for key,title,width,_ratio in volume_widths:
            self.volumes.heading(key,text=title)
            self.volumes.column(key,width=width,anchor="center",stretch=True)
        def resize_volume_columns(event):
            total=max(360,event.width-4)
            for key,_title,_width,ratio in volume_widths:
                self.volumes.column(key,width=max(46,int(total*ratio)))
        self.volumes.bind("<Configure>",resize_volume_columns)
        self.volumes.grid(row=0,column=0,sticky="nsew")
        self.volumes.bind("<<TreeviewSelect>>",lambda _event:self.sync_controls())
        vs=ttk.Scrollbar(volumes,orient="vertical",command=self.volumes.yview)
        vs.grid(row=0,column=1,sticky="ns")
        self.volumes.configure(yscrollcommand=vs.set)
        logs=ttk.LabelFrame(root,text="操作日志",padding=(6,4))
        logs.grid(row=3,column=0,sticky="nsew",padx=20,pady=(0,4))
        logs.columnconfigure(0,weight=1)
        logs.rowconfigure(0,weight=1)
        self.logbox=tk.Text(logs,wrap="word",height=8,font=("Microsoft YaHei UI",9),state="disabled",relief="flat",background="#f5f7fa")
        self.logbox.grid(row=0,column=0,sticky="nsew")
        scroll=ttk.Scrollbar(logs,orient="vertical",command=self.logbox.yview)
        scroll.grid(row=0,column=1,sticky="ns")
        self.logbox.configure(yscrollcommand=scroll.set)
        self.logs=logs

        packages.columnconfigure(0,weight=1)
        packages.rowconfigure(1,weight=1)
        package_toolbar=ttk.Frame(packages)
        package_toolbar.grid(row=0,column=0,columnspan=2,sticky="ew",pady=(0,6))
        ttk.Label(package_toolbar,text="搜索").pack(side="left")
        self.package_search=tk.StringVar(value="")
        search=ttk.Entry(package_toolbar,textvariable=self.package_search,width=32)
        search.pack(side="left",padx=(6,14),fill="x",expand=True)
        self.package_search_entry=search
        ttk.Label(package_toolbar,text="过滤").pack(side="left")
        self.package_filter=tk.StringVar(value="全部")
        filter_box=ttk.Combobox(package_toolbar,textvariable=self.package_filter,state="readonly",
                                values=("全部","可安装","已安装"),width=10)
        filter_box.pack(side="left",padx=(6,0))
        self.package_filter_box=filter_box
        search.state(["disabled"])
        filter_box.state(["disabled"])
        self.package_search.trace_add("write",lambda *_args:self.refresh_packages())
        filter_box.bind("<<ComboboxSelected>>",lambda _event:self.refresh_packages())
        self.package_list=ttk.Treeview(packages,columns=("name","version","status","arch"),show="headings",height=3,selectmode="none")
        package_widths=(("name","软件包",0.32),("version","版本",0.20),("status","状态",0.16),
                        ("arch","架构",0.32))
        for key,title,ratio in package_widths:
            self.package_list.heading(key,text=title)
            self.package_list.column(key,width=180,anchor="w",stretch=False)
        def resize_package_columns(event):
            total=max(420,event.width-4)
            for key,title,ratio in package_widths:
                self.package_list.column(key,width=max(70,int(total*ratio)))
        self.package_list.bind("<Configure>",resize_package_columns)
        self.package_list.grid(row=1,column=0,sticky="nsew")
        package_scroll=ttk.Scrollbar(packages,orient="vertical",command=self.package_list.yview)
        package_scroll.grid(row=1,column=1,sticky="ns")
        self.package_list.configure(yscrollcommand=package_scroll.set)
        package_bar=ttk.Frame(packages)
        package_bar.grid(row=2,column=0,columnspan=2,sticky="ew",pady=(6,0))
        self.package_buttons=[]
        for text,command in (("安装 .ipk…",self.add_packages),("github安装",self.download_packages),
                             ("软件源安装",self.install_selected_from_source),
                             ("卸载所选",self.delete_packages),("刷新",self.refresh_mirror)):
            button=ttk.Button(package_bar,text=text,command=command)
            button.pack(side="left",padx=(0,6))
            self.package_buttons.append(button)
        self.github_button=self.package_buttons[1]
        self.source_button=self.package_buttons[2]
        self.github_button.configure(width=10)
        self.source_button.configure(width=10)
        self.package_hint=ttk.Label(package_bar,text="导入固件后自动解析已安装软件包。",
                                    foreground="#255775")
        self.package_hint.pack(side="right",padx=(10,0))
        self.refresh_packages()

        footer=ttk.Frame(root,padding=(20,2,20,3))
        footer.grid(row=4,column=0,sticky="ew")
        footer.columnconfigure(0,weight=1)
        self.progress=ttk.Progressbar(footer,mode="indeterminate")
        self.progress.grid(row=0,column=0,columnspan=4,sticky="ew",pady=(0,3))
        ttk.Label(footer,textvariable=self.status,wraplength=0,anchor="w").grid(row=1,column=0,sticky="sw")
        self.volume_button=ttk.Button(footer,text="导出所选卷…",command=self.pick_volume,style="Action.TButton")
        self.volume_button.grid(row=1,column=1,padx=6,sticky="se")
        self.export_button=ttk.Button(footer,text="生成固件…",command=self.pick_output,style="Action.TButton")
        self.export_button.grid(row=1,column=2,sticky="se")
        self.stop_button=ttk.Button(footer,text="强制结束",command=self.force_stop,style="Action.TButton")
        self.stop_button.grid(row=1,column=3,padx=(6,0),sticky="se")

        self.restore_preset()
        self.sync_controls()
        root.after(70,self.poll)

    def restore_preset(self):
        try:
            preset=Preset.read(self.preset_path)
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            self.status.set("上次自定义设置读取失败，可重新设置或导入预设")
            self.note(self.status.get())
            return
        self.options,self.filename=preset.options,preset.filename
        self.status.set("已加载上次自定义设置")

    def note(self,line):
        self.logbox.configure(state="normal")
        text=f"{datetime.now():%H:%M:%S}  {line}\n"
        self.logbox.insert("end",text)
        self.logbox.see("end")
        self.logbox.configure(state="disabled")
        try:
            with LOG.open("a",encoding="utf-8") as log:
                log.write(text)
        except OSError:
            pass

    def load_installed_packages(self):
        self.installed_packages=[]
        self.package_workspace=None
        if self.work_dir and (Path(self.work_dir)/'rootfs').is_dir():
            self.package_workspace=Path(self.work_dir)
        if self.image and self.image.root:
            try:
                from PySquashfsImage import SquashFsImage
                from package_manager import parse_status
                with SquashFsImage.from_bytes(self.image.root) as fs:
                    node=fs.select('/usr/lib/opkg/status')
                    if node is not None and getattr(node,'is_file',False):
                        self.installed_packages=parse_status(node.read_text(errors='replace'))
            except Exception as error:
                self.note(f'读取已安装软件包失败：{error}')
        self.refresh_packages()
        self.tabs.select(self.packages_tab)

    def set_package_buttons(self,enabled):
        for button in self.package_buttons:
            button.state(('!disabled',) if enabled else ('disabled',))

    def set_package_search_enabled(self,enabled):
        if not hasattr(self,"package_search_entry"):
            return
        state=("!disabled",) if enabled else ("disabled",)
        self.package_search_entry.state(state)
        self.package_filter_box.state(state)

    def set_package_list_enabled(self,enabled):
        if not hasattr(self,"package_list"):
            return
        self.package_list.configure(selectmode="extended" if enabled else "none")
        if not enabled:
            selected=self.package_list.selection()
            if selected:
                self.package_list.selection_remove(*selected)

    def refresh_packages(self):
        self.package_list.delete(*self.package_list.get_children())
        if not self.image:
            self.package_list_loaded=False
            self.set_package_buttons(False)
            self.set_package_search_enabled(False)
            self.set_package_list_enabled(False)
            self.package_hint.configure(text='导入固件后自动解析已安装软件包。')
            return
        if self.detect_package_format()=="apk":
            self.package_list_loaded=False
            self.set_package_buttons(False)
            self.set_package_search_enabled(False)
            self.set_package_list_enabled(False)
            self.package_buttons[0].configure(text="安装 .apk…")
            if not self.running:
                self.package_buttons[0].state(("!disabled",))
            self.package_hint.configure(
                text='apk 固件（25.12+）：可安装 .apk（实验性）；在线列表/卸载暂不支持。')
            return
        self.package_buttons[0].configure(text="安装 .ipk…")
        query=self.package_search.get().strip().casefold() if hasattr(self,"package_search") else ""
        mode=self.package_filter.get() if hasattr(self,"package_filter") else "全部"

        def fuzzy(text):
            text=text.casefold()
            if not query:
                return True
            if all(token in text for token in query.split()):
                return True
            position=0
            for character in query:
                position=text.find(character,position)
                if position<0:
                    return False
                position+=1
            return True

        installed={row.get('Package','') for row in self.installed_packages}
        shown=0
        if mode in ("全部","已安装"):
            for row in sorted(self.installed_packages,key=lambda item:item.get('Package','').casefold()):
                name=row.get('Package','')
                version=row.get('Version','')
                if not fuzzy(name+" "+version):
                    continue
                status=row.get('Status','')
                status='已安装' if 'installed' in status else status
                self.package_list.insert('','end',values=(name,version,status,row.get('Architecture','')))
                shown+=1
        added=0
        if mode in ("全部","可安装"):
            for name,package in sorted(self.available_packages.items(),key=lambda item:item[0].casefold()):
                if name in installed:
                    continue
                version=package.get('Version','')
                if not fuzzy(name+" "+version):
                    continue
                self.package_list.insert('','end',values=(name,version,
                    '可安装',package.get('Architecture','')))
                added+=1
                shown+=1
        self.set_package_buttons(not self.running and self.image is not None)
        visible=f"显示 {shown} 个"
        if self.mirror is not None:
            source=f"{self.mirror.format.upper()} · {self.mirror.base}"
            if any('/kmods/' in feed.url for feed in self.mirror.feeds):
                source+=' · kmods'
            self.package_hint.configure(
                text=f'已安装 {len(self.installed_packages)} 个 · 可用 {added} 个 · {visible} · {source}')
        elif self.installed_packages:
            self.package_hint.configure(text=f'已安装软件包：{len(self.installed_packages)} 个 · {visible}    来源：/usr/lib/opkg/status')
        else:
            self.package_hint.configure(text='未找到 /usr/lib/opkg/status；此固件可能不是 OpenWrt 包格式。')
        self.package_list_loaded=True
        self.set_package_search_enabled(not self.running and self.package_list_loaded)
        self.set_package_list_enabled(not self.running and self.package_list_loaded)

    def refresh_mirror(self,auto=False):
        if not self.image:
            return
        release=(self.image.release or {}).get('DISTRIB_RELEASE','')
        target=(self.image.release or {}).get('DISTRIB_TARGET','')
        arch=(self.image.release or {}).get('DISTRIB_ARCH','') or self.target_arch
        rootfs=(Path(self.work_dir)/'rootfs') if self.work_dir else None
        image=self.image
        def work(report):
            import mirror_support
            mirror=mirror_support.resolve(release,target,arch,rootfs,report,
                                          family=self.firmware_family,
                                          kernel=self.target_kernel)
            mirror=mirror_support.ensure_kmods(mirror,release,target,self.target_kernel)
            if not mirror.base:
                return mirror,None
            if self.package_workspace is not None:
                mirror_support.write_feed(self.package_workspace,mirror,report)
                from package_manager import rebuild
                root=rebuild(image.root,self.package_workspace,report)
                return mirror,root
            return mirror,None
        def done(result):
            mirror,root=result
            self.mirror=mirror
            self.package_format=mirror.format
            if root is not None:
                self.image=replace(self.image,root=root,edited=True)
            self.available_packages=mirror.packages
            self.refresh_packages()
            if mirror.base:
                self.note(f'软件源已自动更新：{mirror.base}（{mirror.format.upper()}，{len(mirror.packages)} 个包）')
            else:
                self.note('软件源更新失败，已保留原软件源。')
        self.run('自动更新软件源并刷新软件包列表…',work,done)

    def apply_wifi_mode(self):
        from wifi_support import set_mode
        mode=self.wifi_mode.get()
        set_mode(mode)
        self.note("Wi-Fi 处理方式："+("剔除（删除驱动和配置）" if mode=="strip" else "修复（保留开源/闭源）"))
        if not self.image or not self.image.root or not self.package_workspace:
            return
        image=self.image
        def work(report):
            from wifi_support import ensure_wifi_firmware,strip_wifi
            if mode=="strip":
                changed=strip_wifi(self.package_workspace,report)
            else:
                changed=ensure_wifi_firmware(image,self.package_workspace,PACKAGE_CACHE,report)
            if not changed:
                return None
            from package_manager import rebuild
            return rebuild(image.root,self.package_workspace,report)
        def done(root):
            if root is None:
                self.note("Wi-Fi 已符合所选处理方式，未修改固件。")
                return
            self.image=replace(self.image,root=root,edited=True)
            try:
                from package_manager import parse_status,read_status
                _,text=read_status(self.package_workspace)
                self.installed_packages=parse_status(text)
            except Exception:
                pass
            self.refresh_packages()
            self.note("已按所选方式处理 Wi-Fi 并重建 rootfs。")
        self.run("处理 Wi-Fi 驱动与配置…",work,done)

    def detect_package_format(self):
        """Return ``opkg``, ``apk`` or an empty string for the loaded rootfs."""
        rootfs=Path(self.package_workspace)/"rootfs" if self.package_workspace else None
        if rootfs is not None:
            try:
                if (rootfs/"usr/lib/opkg/status").is_file():
                    return "opkg"
                if (rootfs/"lib/apk/db/installed").is_file():
                    return "apk"
            except OSError:
                pass
        image=self.image
        if image is not None and image.root:
            try:
                from PySquashfsImage import SquashFsImage
                with SquashFsImage.from_bytes(image.root) as fs:
                    if fs.select("/usr/lib/opkg/status") is not None:
                        return "opkg"
                    if fs.select("/lib/apk/db/installed") is not None:
                        return "apk"
            except Exception:
                pass
        return ""

    def package_manager_supported(self):
        if self.detect_package_format()=="apk":
            messagebox.showinfo(APP,
                "此固件使用 apk 包管理（ImmortalWrt/OpenWrt 25.12+）。\n\n"
                "在线安装列表和卸载暂不支持 apk；安装本地 .apk 可用安装包页的“安装 .apk…”。",
                parent=self.root)
            return False
        return True

    def flash_label(self):
        return {"nand":"NAND","emmc":"eMMC","nor":"NOR"}.get(
            self.storage,self.storage.upper() if self.storage else "未知")

    def active_dtb(self):
        if self.migration is not None:
            return self.migration.dtb
        if self.synced_tree:
            return self.synced_tree[1]
        image=self.image
        if image is not None and image.kernel:
            try:
                from kernel_fit import KernelFit
                fit=KernelFit.parse(image.kernel)
                return fit.tree(fit.default_tree)
            except Exception:
                return None
        return None

    def detect_storage(self):
        image=self.image
        if image is not None:
            if getattr(image,"gpt",None):
                return "emmc"
            if getattr(image,"ubi",None):
                return "nand"
        dtb=self.active_dtb()
        if dtb:
            try:
                from firmware import fdt
                from device_tree import storage_kind
                value=storage_kind(fdt(dtb)[1])
                return "" if value=="unknown" else value
            except Exception:
                return ""
        return ""

    def maybe_refresh_storage(self):
        if self.migration is not None:
            key=("migration",id(self.migration.dtb))
        elif self.synced_tree:
            key=("tree",id(self.synced_tree[1]))
        elif self.image is not None:
            key=("image",id(self.image))
        else:
            key=None
        if key==self.storage_key:
            return self.storage
        self.storage_key=key
        value=self.detect_storage()
        if value and value!=self.storage:
            self.storage=value
            if self.device_base:
                self.note(f"闪存类型已重新识别：{self.flash_label()}")
                self.update_device_text()
        elif value and not self.storage:
            self.storage=value
        return self.storage

    def update_device_text(self):
        if not self.device_base:
            return
        self.device_text.set(f"{self.device_base}    闪存：{self.flash_label()}")

    def output_model_name(self):
        dtb=self.active_dtb()
        if dtb:
            try:
                from firmware import fdt,strings
                nodes=fdt(dtb)[1]
                root=nodes.get("/",{})
                model=root.get("model",b"")
                text=model.decode("utf-8","replace").split("\x00",1)[0].strip() if model else ""
                if not text:
                    for value in strings(root.get("compatible",b"")):
                        text=value.decode("utf-8","replace")
                        if "," in text:
                            break
                if text:
                    text=re.sub(r'[<>:"/\\|?*]+','-',text.replace(",","_"))
                    text=re.sub(r"\s+","-",text)
                    text=re.sub(r"-{2,}","-",text).strip("-._")
                    return re.sub(r"[-_](?:emmc|nand|nor)$","",text) or "firmware"
            except Exception:
                pass
        image=self.image
        raw=""
        if image is not None:
            raw=getattr(image,"board","") or getattr(image,"model","")
        raw=raw or "firmware"
        raw=re.sub(r'[<>:"/\\|?*]+','-',raw)
        raw=re.sub(r"\s+","-",raw)
        raw=re.sub(r"-{2,}","-",raw).strip("-._")
        raw=re.sub(r"[-_](?:emmc|nand|nor)$","",raw)
        return raw or "firmware"

    def output_base_name(self,suffix):
        parts=[self.output_model_name(),self.maybe_refresh_storage() or "unknown"]
        if parts[1]=="nand":
            capacity=self.target_nand_mb or self.nand_capacity_mb()
            if capacity:
                parts.append(f"{capacity}MB")
        low=(suffix or "").lower()
        if "factory" in low:
            parts.append("factory")
        elif "ubi" in low:
            parts.append("ubi")
        parts.append("nowifi" if self.wifi_mode.get()=="strip" else "wifi")
        return "-".join(parts)

    def nand_capacity_mb(self):
        dtb=self.active_dtb()
        if not dtb:
            return 0
        try:
            from firmware import fdt,strings
            nodes=fdt(dtb)[1]
        except Exception:
            return 0
        flash=""
        for path,props in nodes.items():
            compat=strings(props.get("compatible",b""))
            if not any("spi-nand" in name or "nmbm" in name for name in compat):
                continue
            reg=props.get("reg",b"")
            if len(reg)==8:
                return round(struct.unpack(">II",reg)[1]/1024**2)
            flash=path
            break
        ends=[]
        if flash:
            prefix=flash+"/partitions/partition@"
            for path,props in nodes.items():
                if not path.startswith(prefix):
                    continue
                reg=props.get("reg",b"")
                if len(reg)==8:
                    start,size=struct.unpack(">II",reg)
                    ends.append(start+size)
        total=max(ends) if ends else 0
        if not total:
            return 0
        for capacity in (64,128,256,512,1024):
            if total<=capacity*1024**2:
                return capacity
        return 0

    def auto_nand_target(self):
        if self.storage!="nand" or self.image is None:
            return 0
        size=len(self.image.root or b"")+len(self.image.kernel or b"")
        if 95*1024**2 < size < 200*1024**2:
            return 256
        if 200*1024**2 <= size < 450*1024**2:
            return 512
        return 0

    def ensure_package_workspace(self,report=None):
        if self.work_dir and (Path(self.work_dir)/'rootfs').is_dir():
            self.package_workspace=Path(self.work_dir)
            return self.package_workspace
        raise ValueError('工作目录尚未准备好，请重新导入固件。')

    def work_temp(self,prefix):
        if not self.work_dir:
            raise ValueError('工作目录尚未准备好，请重新导入固件。')
        base=Path(self.work_dir)/'.tmp'
        base.mkdir(parents=True,exist_ok=True)
        return Path(tempfile.mkdtemp(prefix=prefix,dir=str(base)))

    def package_cache_dir(self):
        try:
            PACKAGE_CACHE.mkdir(parents=True,exist_ok=True)
            return PACKAGE_CACHE
        except OSError:
            return Path(self.work_dir)/'.tmp'

    def clear_package_cache(self):
        """Remove cached package files; keep only the URL/package history."""
        from package_store import ONLINE_INDEX
        root=self.package_cache_dir()
        if not root.is_dir():
            return
        for item in root.iterdir():
            if item.name == ONLINE_INDEX:
                continue
            try:
                if item.is_dir():
                    shutil.rmtree(item,ignore_errors=True)
                else:
                    item.unlink()
            except OSError:
                pass

    def cleanup_work_temp(self):
        if not self.work_dir:
            return
        base=Path(self.work_dir)/'.tmp'
        try:
            if base.is_dir() and not any(base.iterdir()):
                base.rmdir()
        except OSError:
            pass

    def installed_package_set(self):
        from package_manager import parse_status,read_status
        installed=set()
        try:
            _,text=read_status(self.package_workspace)
        except Exception:
            return installed
        for row in parse_status(text):
            installed.add(row.get('Package',''))
            for provide in row.get('Provides','').split(','):
                provide=provide.split('(')[0].strip()
                if provide:
                    installed.add(provide)
        return installed

    def firmware_feed_entries(self):
        import opkg_feed
        text=''
        rootfs=Path(self.package_workspace)/'rootfs' if self.package_workspace else None
        if rootfs is not None:
            try:
                path=rootfs/'etc/opkg/distfeeds.conf'
                if path.is_file():
                    text=path.read_text(encoding='utf-8',errors='replace')
            except OSError:
                text=''
        if not text and self.image is not None and self.image.root:
            try:
                from PySquashfsImage import SquashFsImage
                with SquashFsImage.from_bytes(self.image.root) as fs:
                    node=fs.select('/etc/opkg/distfeeds.conf')
                    if node is not None:
                        text=node.read_text(errors='replace')
            except Exception:
                text=''
        return opkg_feed.feed_entries(text)

    def filter_kernel_packages(self,packages,report):
        """Drop packages whose kernel dependency cannot match this firmware."""
        import re
        keep=[]
        skipped=[]
        for package in packages:
            required=""
            for dependency in getattr(package,"depends",[]) or []:
                match=re.search(r'kernel\s*\(\s*=\s*([^)]+)\)',dependency)
                if match:
                    required=match.group(1).strip()
                    break
            if required and self.target_kernel:
                compatible=(self.target_kernel==required
                            or self.target_kernel.startswith(required+"~"))
                if not compatible:
                    skipped.append((package.name,required))
                    continue
            keep.append(package)
        if skipped:
            report('已跳过不兼容内核依赖：'+'、'.join(name for name,_req in skipped[:20]))
        return keep,skipped

    def _install_dependency_files(self,packages,installed,report,bundle_dir=None):
        import opkg_feed
        from package_manager import install_ipk,validate_ipk
        if not packages:
            return []
        temp=self.work_temp('deps-')
        names=[]
        try:
            paths=opkg_feed.download(packages,temp,report)
        except Exception as error:
            report(f'依赖下载失败：{error}')
            return names
        for path in paths:
            try:
                validate_ipk(path,self.target_arch,self.target_kernel,report)
            except Exception as error:
                report(f'跳过不兼容依赖：{error}')
                continue
            if bundle_dir is not None:
                try:
                    shutil.copy2(path,Path(bundle_dir)/Path(path).name)
                except OSError:
                    pass
            try:
                name=install_ipk(self.package_workspace,path,report)
            except Exception as error:
                report(f'依赖安装失败：{error}')
                continue
            names.append(name)
            installed.add(name)
        shutil.rmtree(temp,ignore_errors=True)
        self.cleanup_work_temp()
        return names

    def persist_feed_mirror(self,feeds,base,report):
        rootfs=Path(self.package_workspace)/'rootfs'
        path=rootfs/'etc/opkg/distfeeds.conf'
        if not path.is_file():
            return False
        mapping={name:url for name,url in feeds}
        try:
            lines=path.read_text(encoding='utf-8',errors='replace').splitlines()
        except OSError:
            return False
        changed=False
        output=[]
        for line in lines:
            parts=line.split()
            if len(parts)>=3 and parts[0] in ('src/gz','src') and parts[1] in mapping:
                if parts[2]!=mapping[parts[1]]:
                    parts[2]=mapping[parts[1]]
                    line=' '.join(parts)
                    changed=True
            output.append(line)
        if not changed:
            return False
        path.write_text('\n'.join(output)+'\n',encoding='utf-8',newline='\n')
        report(f'已自动更换软件源：{base}')
        try:
            from mirror_support import Mirror
            release=(self.image.release or {}).get('DISTRIB_RELEASE','') if self.image else ''
            target=(self.image.release or {}).get('DISTRIB_TARGET','') if self.image else ''
            arch=((self.image.release or {}).get('DISTRIB_ARCH','') if self.image else '') or self.target_arch
            self.mirror=Mirror(base,'opkg',release,target,arch,(),{})
        except Exception:
            pass
        return True

    def fetch_dependency_packages(self,missing,report,*,bundle_dir=None,offline=False):
        """安装缺失依赖；当前软件源找不到时自动更换为备用软件源。"""
        import opkg_feed
        deps=[]
        unresolved=list(missing)
        if offline:
            return deps,unresolved
        release=(self.image.release or {}).get('DISTRIB_RELEASE','') if self.image else ''
        target=(self.image.release or {}).get('DISTRIB_TARGET','') if self.image else ''
        arch=((self.image.release or {}).get('DISTRIB_ARCH','') if self.image else '') or self.target_arch
        entries=self.firmware_feed_entries()
        installed=self.installed_package_set()
        primary_ok=False
        if entries:
            report('正在更新软件源…')
            index=opkg_feed.load_index([url for _name,url in entries],arch,report)
            report(f'软件源已更新：{len(index)} 个包')
            if index:
                primary_ok=True
                packages,unresolved=opkg_feed.resolve(index,installed,unresolved)
                packages,_skipped=self.filter_kernel_packages(packages,report)
                deps.extend(self._install_dependency_files(packages,installed,report,bundle_dir))
        else:
            report('固件没有可用的 opkg 软件源，尝试备用软件源…')
        kernel_optional=[name for name in unresolved
                         if name=='kernel' or name.startswith('kmod-') or name=='vmlinux-btf']
        if kernel_optional:
            unresolved=[name for name in unresolved if name not in kernel_optional]
            report('内核模块依赖未匹配当前固件内核，已跳过：'+'、'.join(kernel_optional[:20]))
        tried=set()
        skipped=[]
        seen_versions=set()
        for label,feeds,persist,base,_version in opkg_feed.fallback_sources(
                arch,release,target,self.firmware_family,entries,
                include_mirrors=not primary_ok):
            if not unresolved:
                break
            family_label=label.split(" ",1)[0]
            version_key=(family_label,_version)
            if _version and version_key in seen_versions:
                continue
            key=tuple(url for _name,url in feeds)
            if key in tried:
                continue
            tried.add(key)
            report(f'尝试备用软件源：{label}')
            if not opkg_feed.probe_feed(feeds):
                continue
            index=opkg_feed.load_index([url for _name,url in feeds],arch,
                                       lambda _msg: None,timeout=20,attempts=1)
            if not index:
                report(f'备用软件源不可用：{label}')
                continue
            if _version:
                seen_versions.add(version_key)
            packages,remaining=opkg_feed.resolve(index,installed,unresolved)
            packages,_kernel_skipped=self.filter_kernel_packages(packages,report)
            keep=[]
            for package in packages:
                name=package.name or ''
                if name=='kernel' or name.startswith('kmod-'):
                    if name not in skipped:
                        skipped.append(name)
                    continue
                keep.append(package)
            remaining=[name for name in remaining if name not in skipped]
            if not keep:
                unresolved=remaining
                continue
            found=self._install_dependency_files(keep,installed,report,bundle_dir)
            deps.extend(found)
            if found:
                report(f'备用软件源 {label} 安装 {len(found)} 个依赖包')
                if persist:
                    self.persist_feed_mirror(feeds,base,report)
            unresolved=remaining
        if skipped:
            report('以下内核模块依赖已跳过：'+'、'.join(skipped[:20]))
        optional={name for name in unresolved
                  if name=='kernel' or name.startswith('kmod-') or name=='vmlinux-btf'}
        ignored=[name for name in unresolved if name in optional]
        unresolved=[name for name in unresolved if name not in optional]
        if ignored:
            report('已忽略内核模块/可选调试依赖：'+'、'.join(ignored[:20]))
        return deps,unresolved

    def install_package_job(self,paths,report,*,bundle_dir=None,source_url="",offline=False):
        from package_manager import install_ipk,missing_dependencies,parse_status,read_status
        from package_manager import rebuild as rebuild_rootfs
        from package_manager import validate_ipk,dedupe_packages,compare_versions,install_apk
        self.ensure_package_workspace(report)
        paths=[Path(path) for path in paths]
        if self.detect_package_format()=="apk":
            import apk_v3
            if any(path.suffix.lower()!=".apk" for path in paths):
                raise ValueError("此固件使用 apk 包管理，只能安装 .apk 软件包。")
            arch=(self.image.release or {}).get("DISTRIB_ARCH","") or self.target_arch
            unique={}
            for path in paths:
                meta,_entries=apk_v3.read_package(path)
                name=meta.get("name") or path.stem
                version=meta.get("version","")
                previous=unique.get(name)
                if previous is None or compare_versions(version,previous[0])>0:
                    unique[name]=(version,path)
            if len(unique)!=len(paths):
                report(f'安装包去重：{len(paths)} 个 → {len(unique)} 个（同名保留最新版）')
            names=[]
            for _version,path in unique.values():
                names.append(install_apk(self.package_workspace,path,report,arch=arch))
            report("apk 依赖需固件内置；本工具不自动下载 apk 依赖。")
            from luci_repair import repair_for_family
            repair_for_family(self.firmware_family,self.package_workspace/'rootfs',set(names),report)
            report('正在重建 rootfs…')
            self.image.root=rebuild_rootfs(self.image.root,self.package_workspace,report)
            self.image.edited=True
            self.package_modified=True
            self.cleanup_work_temp()
            return names,[],[]
        before=len(paths)
        paths=dedupe_packages(paths)
        if len(paths)!=before:
            report(f'安装包去重：{before} 个 → {len(paths)} 个（同名保留最新版）')
        for path in paths:
            validate_ipk(path,self.target_arch,self.target_kernel,report)
        names=[]
        for path in paths:
            names.append(install_ipk(self.package_workspace,path,report))
        missing=missing_dependencies(self.package_workspace,names)
        deps=[]
        unresolved=[]
        if missing:
            report('检测到缺失依赖，自动安装：'+'、'.join(missing[:20]))
            deps,unresolved=self.fetch_dependency_packages(missing,report,
                                                           bundle_dir=bundle_dir,
                                                           offline=offline)
        if not offline:
            from lua_support import ensure_lua_support
            deps.extend(ensure_lua_support(self.package_workspace,set(names)|set(deps),
                                           self.target_arch,report,None,
                                           release=(self.image.release or {}).get('DISTRIB_RELEASE',''),
                                           target=(self.image.release or {}).get('DISTRIB_TARGET',''),
                                           family=self.firmware_family))
        from luci_repair import repair_for_family
        repair_for_family(self.firmware_family,self.package_workspace/'rootfs',
                          set(names)|set(deps),report)
        report('正在重建 rootfs…')
        self.image.root=rebuild_rootfs(self.image.root,self.package_workspace,report)
        self.image.edited=True
        self.package_modified=True
        self.cleanup_work_temp()
        if bundle_dir is not None:
            from package_store import save_bundle
            folder=Path(bundle_dir)
            files=sorted(folder.glob('*.ipk'))
            if files:
                from package_manager import ipk_fields
                package_name=folder.name
                main=next((path for path in files
                           if ipk_fields(path).get('Package')==package_name), files[-1])
                try:
                    name=ipk_fields(main).get('Package') or folder.name
                    save_bundle(self.package_cache_dir(),name,source_url,main,
                                [path for path in files if path!=main],report)
                except Exception as error:
                    report(f'写入本地安装包清单失败：{error}')
        return names,deps,unresolved

    def install_packages_async(self,paths):
        self.run('安装软件包…',lambda report:self.install_package_job(paths,report),
                 self.packages_installed)

    def install_selected_from_source(self):
        if not self.image:
            messagebox.showinfo(APP,"请先导入固件。",parent=self.root)
            return
        selected=self.package_list.selection()
        if not selected:
            messagebox.showinfo(APP,"请先在软件包列表中选择“可安装”的插件，可按住 Ctrl 多选。",parent=self.root)
            return
        entries=[]
        seen=set()
        for item in selected:
            values=self.package_list.item(item,"values")
            if not values:
                continue
            name=str(values[0])
            status=str(values[2]) if len(values)>2 else ""
            if status!="可安装" or name in seen:
                continue
            meta=self.available_packages.get(name)
            if not meta:
                continue
            entries.append((name,meta))
            seen.add(name)
        if not entries:
            messagebox.showinfo(APP,"所选项目中没有可安装插件。",parent=self.root)
            return
        self.install_from_source(entries)

    def install_from_source(self,entries):
        names=[name for name,_meta in entries]
        def work(report):
            from urllib.parse import urljoin
            from parallel_download import download_files
            pending=[]
            for name,meta in entries:
                feed=meta.get("Feed") or ""
                filename=meta.get("Filename") or ""
                if not feed:
                    raise ValueError("软件源条目缺少下载地址，请先刷新软件源。")
                if not filename:
                    version=meta.get("Version") or ""
                    suffix=".apk" if self.detect_package_format()=="apk" else ".ipk"
                    filename=(f"{name}_{version}{suffix}" if suffix==".ipk"
                              else f"{name}-{version}.apk")
                pending.append({"url":urljoin(feed.rstrip("/")+"/",filename),
                                "name":filename,"timeout":120})
            temp=self.work_temp("srcpkg-")
            try:
                report(f"从软件源下载 {len(pending)} 个插件…")
                paths=download_files(pending,temp,report,workers=6,phase="软件源插件")
                return self.install_package_job(paths,report)
            finally:
                shutil.rmtree(temp,ignore_errors=True)
        label=(f"从软件源安装 {names[0]}…" if len(names)==1
               else f"从软件源安装 {len(names)} 个插件…")
        self.run(label,work,self.packages_installed)

    def packages_installed(self,result):
        names,deps,unresolved=result
        self.load_installed_packages()
        self.note('已安装：'+'、'.join(names+(['依赖：'+'、'.join(deps)] if deps else [])))
        self.status.set(f'已安装软件包：{len(names)} 个'+(f'，依赖 {len(deps)} 个' if deps else ''))
        lines=['软件包安装完成并已重建 rootfs。','',f'安装包缓存：{self.package_cache_dir()}','',
               '请继续生成固件。']
        if unresolved:
            lines.extend(('', '软件源中未找到：', '、'.join(unresolved[:20])))
        messagebox.showinfo(APP,'\n'.join(lines),parent=self.root)

    def rebuild_package_workspace(self):
        from package_manager import rebuild
        self.image.root=rebuild(self.image.root,self.package_workspace,self.note)
        self.image.edited=True
        self.package_modified=True
        self.load_installed_packages()

    def install_dependencies(self,names,report):
        from package_manager import missing_dependencies
        missing=missing_dependencies(self.package_workspace,names)
        if not missing:
            return False
        shown='、'.join(missing[:12])+('…' if len(missing)>12 else '')
        self.note('检测到缺失依赖，自动安装：'+shown)
        def work(progress):
            deps,unresolved=self.fetch_dependency_packages(missing,progress)
            if unresolved:
                progress('所有软件源中仍未找到：'+'、'.join(unresolved[:20]))
            if not deps:
                progress('没有可下载的依赖包')
                return []
            progress('已安装依赖：'+'、'.join(deps))
            return deps
        def done(installed_names):
            self.rebuild_package_workspace()
            self.note('依赖安装完成：'+'、'.join(installed_names))
            messagebox.showinfo(APP,'依赖已安装并重建 rootfs。\n请继续生成固件。',parent=self.root)
        self.run('下载并安装依赖…',work,done)
        return True

    def add_packages(self):
        if not self.image or not self.image.root:
            messagebox.showinfo(APP,'请先导入含 rootfs 的固件。',parent=self.root)
            return
        if self.detect_package_format()=="apk":
            title='安装 .apk 软件包（实验性）'
            types=[('OpenWrt apk 软件包','*.apk'),('所有文件','*.*')]
        else:
            title='安装 .ipk 软件包'
            types=[('OpenWrt 软件包','*.ipk'),('所有文件','*.*')]
        values=filedialog.askopenfilenames(parent=self.root,title=title,filetypes=types)
        if not values:
            return
        self.install_packages_async(list(values))

    def download_packages(self):
        if not self.image or not self.image.root:
            messagebox.showinfo(APP,'请先导入含 rootfs 的固件。',parent=self.root)
            return
        if not self.package_manager_supported():
            return
        self.clear_package_cache()
        self.show_package_download(('',[]))

    def format_time(self,value):
        """Format an ISO UTC timestamp as local YYYY-MM-DD HH:MM:SS."""
        if not value:
            return ""
        try:
            parsed=datetime.fromisoformat(str(value).replace("Z","+00:00"))
        except ValueError:
            return str(value)
        if parsed.tzinfo is not None:
            parsed=parsed.astimezone()
        return parsed.strftime("%Y-%m-%d %H:%M:%S")

    def online_package_format(self):
        """Return ``opkg`` or ``apk`` for the imported firmware."""
        fmt=self.detect_package_format()
        if fmt in ("opkg","apk"):
            return fmt
        release=(self.image.release or {}).get("DISTRIB_RELEASE","") if self.image else ""
        match=re.match(r"(\d+)\.(\d+)",release or "")
        if match and (int(match.group(1)),int(match.group(2)))>=(25,12):
            return "apk"
        return "opkg"

    def apk_name_arch(self,name):
        """Architecture suffix in an .apk asset name, if it has one."""
        stem=name[:-4] if name.lower().endswith('.apk') else name
        match=re.search(r'_(x86_64|aarch64(?:_[A-Za-z0-9_]+)?|arm_[A-Za-z0-9_]+|'
                        r'mips[a-z0-9_]*|i386[a-z0-9_]*|riscv64_[A-Za-z0-9_]+|'
                        r'powerpc_[A-Za-z0-9_]+)(?:-openwrt-[0-9.]+)?$',stem)
        return match.group(1) if match else ""

    def feed_archive_info(self,name,arch,release):
        """Package/arch/version for a ``*.tar.gz`` OpenWrt feed asset."""
        lower=name.lower()
        if not lower.endswith('.tar.gz'):
            return None
        stem=name[:-7]
        if stem.endswith('-SNAPSHOT'):
            base,version=stem[:-9],"SNAPSHOT"
        elif '-openwrt-' in stem:
            base,version=stem.rsplit('-openwrt-',1)
        else:
            return None
        if '_' not in base:
            return None
        package,archive_arch=base.split('_',1)
        release=release or ''
        if version=="SNAPSHOT":
            if "SNAPSHOT" not in release.upper():
                return None
        elif not release.startswith(version):
            return None
        from package_manager import arch_compatible
        if not arch_compatible(archive_arch,arch,package):
            return None
        return package,archive_arch,version

    def compatible_package_links(self,links,arch,release,fmt=""):
        """Keep packages for the firmware's package format and hardware.

        Handles ``.ipk``/``.apk`` files and ``*.tar.gz`` feed archives (the
        whole release feed for one architecture and OpenWrt version).
        """
        from package_manager import arch_compatible,compare_versions
        fmt=fmt or self.online_package_format()
        extension=".apk" if fmt=="apk" else ".ipk"
        chosen={}
        archives={}
        for name,url in links:
            lower=name.lower()
            if lower.endswith('.tar.gz'):
                info=self.feed_archive_info(name,arch,release)
                if not info:
                    continue
                package,archive_arch,_version=info
                rank=0 if archive_arch==arch else 1
                previous=archives.get(package)
                if previous is None or rank<previous[0]:
                    archives[package]=(rank,(name,url))
                continue
            if not lower.endswith(extension):
                continue
            stem=name[:-len(extension)]
            if extension==".ipk":
                match=re.match(r"^(.+?)_([0-9][^_]*)_(.+)$",stem)
                if match:
                    package,version,item_arch=match.groups()
                    item_arch=item_arch.split("-openwrt-",1)[0]
                else:
                    package=stem.split('_')[0] if stem else stem
                    version=""
                    item_arch=""
                if not arch_compatible(item_arch,arch,package):
                    continue
            else:
                detected=self.apk_name_arch(stem)
                if detected and not arch_compatible(detected,arch,stem):
                    continue
                package=stem
                version=""
            previous=chosen.get(package)
            if previous is None or compare_versions(version,previous[0])>0:
                chosen[package]=(version,(name,url))
        return [item for _version,item in chosen.values()] + \
               [item for _rank,item in archives.values()]

    def fetch_packages_from_url(self,url,report):
        import html as html_module
        import urllib.parse
        url=url.strip()
        if not url:
            raise ValueError('请填写在线安装包地址')
        if url.lower().endswith(('.ipk','.apk','.tar.gz')):
            name=urllib.parse.unquote(url.rsplit('/',1)[-1])
            report(f'在线安装包：{name}')
            return url,[(name,url)]
        parsed=urllib.parse.urlparse(url)
        host=parsed.netloc.lower()
        parts=[part for part in parsed.path.split('/') if part]
        owner=parts[0] if host.endswith('github.com') and len(parts)>=2 else ''
        repo=parts[1] if owner else ''
        tag=''
        fragment=parsed.fragment or ''
        if fragment.startswith('release-'):
            tag=fragment[len('release-'):]
        if '/releases/tag/' in parsed.path:
            tag=parsed.path.split('/releases/tag/',1)[1].split('/')[0]
        page=''
        if host.endswith('github.com') and owner and repo:
            if not tag:
                with open_url(url.split('#',1)[0],timeout=30) as response:
                    page=response.read().decode('utf-8','replace')
                    final=response.geturl()
                if '/releases/tag/' in final:
                    tag=final.split('/releases/tag/',1)[1].split('/')[0].split('?')[0]
                if not tag:
                    found=re.search(r'/releases/tag/([^"?#/]+)',page)
                    if found:
                        tag=found.group(1)
            if not tag:
                raise ValueError('无法从该地址识别 release 版本，请使用 /releases/tag/<版本> 或 #release-<版本>')
            expanded=f'https://github.com/{owner}/{repo}/releases/expanded_assets/{tag}'
            with open_url(expanded,timeout=30) as response:
                page=response.read().decode('utf-8','replace')
            links=[]
            pattern=re.compile(r'href="(/'+re.escape(owner)+r'/'+re.escape(repo)+
                               r'/releases/download/[^"]+?\.(?:ipk|apk|tar\.gz))"')
            for href in pattern.findall(page):
                href=html_module.unescape(href)
                name=urllib.parse.unquote(href.rsplit('/',1)[-1])
                if name not in [item[0] for item in links]:
                    links.append((name,'https://github.com'+href))
            if not links:
                raise ValueError(f'{owner}/{repo} 的 {tag} 没有 .ipk/.apk/.tar.gz 文件')
            report(f'找到 {len(links)} 个在线安装包（{owner}/{repo} {tag}）')
            return url,links
        # 非 GitHub 地址：当作 HTML 页面解析其中的 .ipk/.apk 链接。
        with open_url(url,timeout=30) as response:
            page=response.read().decode('utf-8','replace')
            final=response.geturl()
        links=[]
        for href in re.findall(r'href="([^"]+?\.(?:ipk|apk|tar\.gz))"',page):
            absolute=urllib.parse.urljoin(final,html_module.unescape(href))
            name=urllib.parse.unquote(absolute.rsplit('/',1)[-1])
            if name not in [item[0] for item in links]:
                links.append((name,absolute))
        if not links:
            raise ValueError('该地址没有找到 .ipk/.apk/.tar.gz 文件')
        report(f'找到 {len(links)} 个在线安装包')
        return url,links

    def fetch_packages(self,report):
        raise ValueError('请通过“在线安装包”窗口手动填写地址')

    def show_package_download(self,result):
        from package_store import load_online
        source_url,links=result
        current_source=[source_url]
        release=(self.image.release or {}).get('DISTRIB_RELEASE','') if self.image.release else ''
        arch=(self.image.release or {}).get('DISTRIB_ARCH','') if self.image.release else ''
        fmt=self.online_package_format()
        extension=".apk" if fmt=="apk" else ".ipk"
        links=self.compatible_package_links(links,arch,release,fmt)
        cache=self.package_cache_dir()
        win=tk.Toplevel(self.root)
        win.title('在线安装包')
        win.transient(self.root)
        win.geometry('960x680')
        frame=ttk.Frame(win,padding=12)
        frame.pack(fill='both',expand=True)
        frame.rowconfigure(2,weight=1)
        frame.columnconfigure(0,weight=1)
        top=ttk.Frame(frame)
        top.grid(row=0,column=0,sticky='ew')
        ttk.Label(top,text='地址').pack(side='left',padx=(0,6))
        url_var=tk.StringVar(value=source_url)
        entry=ttk.Entry(top,textvariable=url_var)
        entry.pack(side='left',fill='x',expand=True)
        ttk.Button(top,text='加载',command=lambda:load_url()).pack(side='right',padx=(6,0))
        hint=ttk.Label(frame,text='请输入在线安装包地址，然后点“加载”。',
                       style='Hint.TLabel')
        hint.grid(row=1,column=0,columnspan=2,sticky='w',pady=(4,6))
        tree=ttk.Treeview(frame,columns=('name','arch'),show='headings',selectmode='extended')
        tree.heading('name',text='安装包')
        tree.heading('arch',text='架构')
        tree.column('name',width=650,anchor='w')
        tree.column('arch',width=160,anchor='center')
        tree.grid(row=2,column=0,sticky='nsew')
        scroll=ttk.Scrollbar(frame,orient='vertical',command=tree.yview)
        scroll.grid(row=2,column=1,sticky='ns')
        tree.configure(yscrollcommand=scroll.set)
        by_iid={}
        def populate(new_links):
            tree.delete(*tree.get_children())
            by_iid.clear()
            for name,url in new_links:
                if name.lower().endswith('.tar.gz'):
                    info=self.feed_archive_info(name,arch,release)
                    item_arch=f"软件源包（{info[1]}）" if info else "软件源包"
                elif fmt=="apk":
                    if name.endswith('_all.apk'):
                        item_arch='all'
                    elif arch and name.endswith(f'_{arch}.apk'):
                        item_arch=arch
                    else:
                        item_arch='apk（按包内架构）'
                elif name.endswith('_all.ipk'):
                    item_arch='all'
                elif arch and name.endswith(f'_{arch}.ipk'):
                    item_arch=arch
                else:
                    item_arch='其他架构'
                iid=tree.insert('','end',values=(name,item_arch))
                by_iid[iid]=(name,url,item_arch)
            hint.configure(text=f'共 {len(new_links)} 个 {extension}；'
                                f'当前固件包格式：{"apk" if fmt=="apk" else "opkg/ipk"}。')
        populate(links)

        ttk.Label(frame,text='已安装记录（可多选或双击；按网址重新下载该版本全部匹配安装包）：',
                  style='Hint.TLabel').grid(row=3,column=0,columnspan=2,sticky='w',pady=(10,4))
        history=ttk.Treeview(frame,columns=('package','source','used'),show='headings',height=4,
                             selectmode='extended')
        history.heading('package',text='安装包名')
        history.heading('source',text='来源网址')
        history.heading('used',text='最后使用时间')
        history.column('package',width=260,anchor='w')
        history.column('source',width=450,anchor='w')
        history.column('used',width=170,anchor='center')
        history.grid(row=4,column=0,sticky='nsew')
        history_scroll=ttk.Scrollbar(frame,orient='vertical',command=history.yview)
        history_scroll.grid(row=4,column=1,sticky='ns')
        history.configure(yscrollcommand=history_scroll.set)
        history_by_iid={}
        def refresh_history():
            history.delete(*history.get_children())
            history_by_iid.clear()
            for record in load_online(cache):
                packages=record.get('package','')
                if isinstance(packages,list):
                    packages='、'.join(packages)
                stamp=record.get('last_used_at') or record.get('installed_at') or ''
                iid=history.insert('','end',values=(packages,
                                                    record.get('source',''),
                                                    self.format_time(stamp)))
                history_by_iid[iid]=record
        refresh_history()

        def load_url():
            value=url_var.get().strip()
            if not value:
                return
            hint.configure(text='正在加载在线安装包…')
            win.config(cursor='watch'); win.update_idletasks()
            try:
                _,new_links=self.fetch_packages_from_url(value,self.note)
                current_source[0]=value
                new_links=self.compatible_package_links(new_links,arch,release,fmt)
                if not new_links:
                    raise ValueError(f'没有与当前固件兼容的安装包（需要 {extension}）')
                populate(new_links)
            except Exception as error:
                messagebox.showerror(APP,f'加载在线安装包失败：{error}',parent=win)
            finally:
                win.config(cursor='')
        def selected():
            return [by_iid[i] for i in tree.selection()]
        def selected_history():
            return [history_by_iid[i] for i in history.selection() if i in history_by_iid]
        def install():
            items=selected()
            if not items:
                records=selected_history()
                if records:
                    win.destroy()
                    self.download_history(records)
                    return
                items=list(by_iid.values())
                if not items:
                    messagebox.showinfo(APP,'请先加载或选择在线安装包。',parent=win)
                    return
            win.destroy()
            # Install every compatible package of the selected source; when the
            # user selected only some rows, honour that narrower selection.
            self.download_and_install(items,source_url=current_source[0])
        def use_history(event=None):
            records=selected_history()
            if not records:
                return
            win.destroy()
            self.download_history(records)
        history.bind('<Double-1>',use_history)

        bar=ttk.Frame(frame)
        bar.grid(row=5,column=0,sticky='ew',pady=(8,0))
        ttk.Button(bar,text='下载并安装',command=install,style='Action.TButton').pack(side='left')
        ttk.Button(bar,text='取消',command=win.destroy).pack(side='right')
        ttk.Label(frame,text=f'按固件包格式（{extension}）与硬件过滤，批量下载该版本全部匹配安装包'
                             '（ipk 依赖自动补齐）；在线下载不使用本地缓存。',
                  foreground='#255775').grid(row=6,column=0,columnspan=2,sticky='w',pady=(6,0))
        win.grab_set()

    def download_history(self,records):
        """Re-fetch the release URLs of remembered installs and install every match."""
        arch=(self.image.release or {}).get('DISTRIB_ARCH','') if self.image.release else ''
        release=(self.image.release or {}).get('DISTRIB_RELEASE','') if self.image.release else ''
        def work(report):
            from urllib.parse import unquote
            from package_store import touch_online
            cache=self.package_cache_dir()
            for record in records:
                if record.get('source'):
                    touch_online(cache,record['source'])
            fmt=self.online_package_format()
            items=[]; seen=set()
            for record in records:
                source=record.get('source') or ''
                found=[]
                raw=record.get('download')
                if isinstance(raw,str):
                    raw=[raw]
                recorded=[url for url in (raw or []) if url]
                candidates=[(unquote(url.rsplit('/',1)[-1]),url) for url in recorded]
                if len(recorded)>1:
                    found=self.compatible_package_links(candidates,arch,release,fmt)
                else:
                    # A single link may come from an older record; re-parse the
                    # release so the whole matching set is fetched and recorded.
                    if source and (not recorded or source.rstrip('/')!=recorded[0].rstrip('/')):
                        try:
                            _,links=self.fetch_packages_from_url(source,report)
                            found=self.compatible_package_links(links,arch,release,fmt)
                        except Exception as error:
                            report(f'读取 {source} 失败：{error}')
                    if not found and recorded:
                        found=self.compatible_package_links(candidates,arch,release,fmt)
                if not found:
                    packages=record.get('package')
                    if isinstance(packages,list):
                        packages='、'.join(packages)
                    name=record.get('main') or packages or ''
                    url=(recorded[0] if recorded else source)
                    if url:
                        found=[(name,url)]
                for name,url in found:
                    key=(name,url)
                    if key in seen:
                        continue
                    seen.add(key)
                    items.append((name,url,'',source or url))
            return items
        def done(items):
            if not items:
                messagebox.showerror(APP,'没有找到与所选记录匹配的在线安装包。',parent=self.root)
                return
            self.download_and_install(items)
        self.run('读取在线安装包信息…',work,done)

    def download_and_install(self,items,*,source_url=""):
        from package_store import record_online
        cache=self.package_cache_dir()
        fmt=self.online_package_format()
        def work(report):
            from package_manager import arch_compatible,compare_versions,ipk_fields
            temp=self.work_temp('netpkg-')
            downloaded=[]
            try:
                pending=[]
                for item in items:
                    name=item[0]; url=item[1]
                    item_arch=item[2] if len(item)>2 else ''
                    source=(item[3] if len(item)>3 else '') or source_url or url
                    if not url:
                        continue
                    pending.append({'url':url,'name':name,
                                    'timeout':600 if name.lower().endswith('.tar.gz') else 120,
                                    'source':source,'arch':item_arch})
                if pending:
                    from parallel_download import download_files
                    paths=download_files(pending,temp,report,workers=6,
                                         phase='在线安装包')
                    for entry,path in zip(pending,paths):
                        downloaded.append({'path':path,'name':entry['name'],
                                           'url':entry['url'],'source':entry['source'],
                                           'arch':entry['arch'],'fields':None})
                if not downloaded:
                    raise ValueError('没有可下载的安装包。')
                expanded=[]
                for index,entry in enumerate(downloaded):
                    if entry['name'].lower().endswith('.tar.gz'):
                        report(f'展开软件源包 {entry["name"]}…')
                        folder=temp/f'feed-{index}'
                        folder.mkdir(parents=True,exist_ok=True)
                        try:
                            with tarfile.open(entry['path'],'r:*') as archive:
                                for member in archive.getmembers():
                                    if not member.isfile():
                                        continue
                                    lower=member.name.lower()
                                    if fmt=="apk":
                                        if not lower.endswith('.apk'):
                                            continue
                                    elif not lower.endswith('.ipk'):
                                        continue
                                    handle=archive.extractfile(member)
                                    if handle is None:
                                        continue
                                    target=folder/Path(member.name).name
                                    target.write_bytes(handle.read())
                                    expanded.append({'path':target,'name':target.name,
                                                     'url':entry['url'],
                                                     'source':entry['source'],
                                                     'arch':'','fields':None})
                        except Exception as error:
                            report(f'展开 {entry["name"]} 失败：{error}')
                        continue
                    expanded.append(entry)
                downloaded=expanded
                if not downloaded:
                    raise ValueError('软件源包里没有与当前固件匹配的安装包。')
                chosen={}
                for entry in downloaded:
                    path=entry['path']
                    if fmt=="apk":
                        import apk_v3
                        meta,_entries=apk_v3.read_package(path)
                        package=meta.get('name') or entry['name']
                        version=meta.get('version','')
                        package_arch=meta.get('arch','')
                        entry['fields']=meta
                        if not arch_compatible(package_arch,self.target_arch,package):
                            report(f'跳过 {entry["name"]}：架构 {package_arch} 与 {self.target_arch} 不匹配')
                            continue
                    else:
                        if path.suffix.lower()!='.ipk':
                            report(f'跳过 {entry["name"]}：当前固件需要 .ipk 安装包')
                            continue
                        try:
                            from package_manager import validate_ipk
                            fields=validate_ipk(path,self.target_arch,self.target_kernel,
                                                lambda _m: None)
                        except Exception as error:
                            report(f'跳过 {entry["name"]}：{error}')
                            continue
                        package=fields.get('Package') or entry['name']
                        version=fields.get('Version','')
                        package_arch=fields.get('Architecture','')
                        entry['fields']=fields
                        if not arch_compatible(package_arch,self.target_arch,package):
                            report(f'跳过 {entry["name"]}：架构 {package_arch} 与 {self.target_arch} 不匹配')
                            continue
                    previous=chosen.get(package)
                    if previous is None:
                        chosen[package]=entry
                    else:
                        previous_version=(previous['fields'].get('Version')
                                          or previous['fields'].get('version',''))
                        if compare_versions(version,previous_version)>0:
                            chosen[package]=entry
                selected=list(chosen.values())
                if not selected:
                    raise ValueError('下载的安装包与当前固件不匹配（架构或包格式）。')
                names='、'.join(entry['fields'].get('Package') or entry['fields'].get('name')
                               or entry['name'] for entry in selected)
                report(f'批量安装 {len(selected)} 个安装包：{names}')
                result=self.install_package_job([entry['path'] for entry in selected],report)
                groups={}
                for entry in selected:
                    fields=entry['fields']
                    package=(fields.get('Package') or fields.get('name') or entry['name'])
                    version=(fields.get('Version') or fields.get('version') or '')
                    package_arch=(fields.get('Architecture') or fields.get('arch') or '')
                    group=groups.setdefault(entry['source'],{'packages':[],'downloads':[]})
                    group['packages'].append((package,version,package_arch))
                    group['downloads'].append(entry['url'])
                for source,group in groups.items():
                    record_online(cache,source,group['packages'],group['downloads'])
                    names='、'.join(name for name,_version,_arch in group['packages'])
                    report(f'已保存在线包记录：{names} ← {source}')
                return result
            finally:
                shutil.rmtree(temp,ignore_errors=True)
        def done(result):
            self.clear_package_cache()
            self.packages_installed(result)
        self.run('下载并安装网络安装包…',work,done)

    def delete_packages(self):
        if not self.image or not self.image.root:
            messagebox.showinfo(APP,'请先导入含 rootfs 的固件。',parent=self.root)
            return
        if not self.package_manager_supported():
            return
        selected=self.package_list.selection()
        if not selected:
            messagebox.showinfo(APP,'请先选择要卸载的软件包。',parent=self.root)
            return
        names=[self.package_list.item(item,'values')[0] for item in selected]
        if not messagebox.askyesno(APP,'确定卸载以下软件包？\n\n'+'\n'.join(names),parent=self.root):
            return
        try:
            self.ensure_package_workspace()
            from package_manager import uninstall
            count=uninstall(self.package_workspace,names,self.note)
            self.rebuild_package_workspace()
            self.note(f'已卸载 {count} 个软件包')
            self.status.set(f'已卸载 {count} 个软件包')
        except Exception as error:
            messagebox.showerror(APP,f'卸载软件包失败：{error}',parent=self.root)

    def open_package_dir(self):
        if self.source is None:
            messagebox.showinfo(APP,'请先导入固件。',parent=self.root)
            return
        try:
            os.startfile(self.source.parent)
        except OSError as error:
            messagebox.showerror(APP,f'无法打开固件目录：{error}',parent=self.root)

    def save_licenses(self):
        archive=Path(__file__).with_name("repacker-source.zip")
        value=filedialog.asksaveasfilename(parent=self.root,title="保存源代码和许可证",
            initialfile=archive.name,defaultextension=".zip",filetypes=[("ZIP","*.zip")])
        if value:
            shutil.copyfile(archive,value)

    def callback_exception(self,kind,error,frames):
        self.note("界面操作失败："+str(error))
        try:
            with LOG.open("a",encoding="utf-8") as log:
                traceback.print_exception(kind,error,frames,file=log)
        except OSError:
            pass
        messagebox.showerror(APP,str(error),parent=self.root)

    def sync_controls(self):
        available=not self.running
        if self.image is not None and self.detect_package_format()=="apk":
            self.set_package_buttons(False)
            if available:
                self.package_buttons[0].state(("!disabled",))
        else:
            self.set_package_buttons(available and self.image is not None)
        self.set_package_search_enabled(
            available and self.image is not None and self.package_list_loaded)
        self.set_package_list_enabled(
            available and self.image is not None and self.package_list_loaded)
        self.maybe_refresh_storage()
        identified=bool(self.image and (self.migration or self.image.output_suffix()))
        factory=identified and not self.migration and self.image.output_suffix()=="-factory.bin"
        active=available and self.image is not None and bool(self.image.root or self.image.ubi or self.image.kernel)
        editable=bool(self.image and (self.migration or self.image.can_customize()))
        self.settings_button.state(("!disabled",) if available else ("disabled",))
        customised=bool(self.image and ((self.options and self.options.active()) or self.device_settings.active()))
        self.settings_button.configure(text="设置（已应用 DTS）…" if self.migration
                                       else "设置（已自定义）…" if customised else "设置…")
        self.fit_button.state(("!disabled",) if available else ("disabled",))
        for widget in (self.wifi_repair_button,self.wifi_strip_button):
            widget.state(("!disabled",) if available else ("disabled",))
        for button,enabled in ((self.pick,available),
                               (self.export_button,available),
                               (self.stop_button,self.running),
                               (self.volume_button,available and self.image is not None
                                and bool(self.image.ubi or self.image.gpt)
                                and bool(self.volumes.selection()))):
            button.state(("!disabled",) if enabled else ("disabled",))
        if not self.image:
            explanation="可先设置自定义配置。点击生成固件时，可直接选择源固件。"
        elif not editable and not factory:
            explanation=self.image.restriction or "当前格式不支持写入自定义配置。"
        elif factory and self.options and self.options.active() and not self.image.factory_customize:
            explanation="此 factory 格式不支持写入自定义设置。"
        elif factory and self.options and self.options.active():
            explanation="自定义设置写入 factory，首次启动应用并创建新的可写层。"
        elif self.options and self.options.active():
            explanation="首次启动应用自定义设置。"+(f" 后台 http://{self.options.address}" if self.options.address else "")
        elif not self.keep.get():
            explanation="生成固件，跳过从可写层导出配置。"
        elif editable and (self.image.overlay_present() or self.image.embedded_config):
            explanation="把 /etc/config 写入 sysupgrade.bin，首次启动自动应用。"
        elif factory and self.image.overlay_present():
            explanation="把原 rootfs_data 可写层写入 factory。"
        else:
            explanation="此镜像没有可用的可写层。"
        if self.migration:
            explanation+=" 已应用的 DTS 将一并写入固件。"
        self.config_text.set(explanation)

    def pick_image(self, *, then=None):
        value=filedialog.askopenfilename(parent=self.root,title="导入固件或闪存备份",filetypes=FORMATS)
        if value:
            self.load(Path(value),then=then)

    def load(self,path,*,then=None):
        wifi_mode=self.wifi_mode.get()
        for editor in (self.fit_editor,self.dts_editor):
            if editor:
                editor.destroy()
        self.fit_editor=None
        self.dts_editor=None
        self.synced_tree=None
        self.package_root=None
        self.installed_packages=[]
        self.available_packages={}
        self.package_list_loaded=False
        self.mirror=None
        self.package_format=""
        self.package_workspace=None
        self.work_dir=None
        self.package_modified=False
        self.force_export=False
        self.firmware_family="unknown"
        self.target_arch=""
        self.target_kernel=""
        self.target_nand_mb=0
        self.refresh_packages()
        self.source=path
        self.image=None
        self.stack.close()
        self.stack=ExitStack()
        self.volumes.delete(*self.volumes.get_children())
        self.device_text.set("正在识别固件源…")
        self.target_text.set("等待识别平台")
        self.file_text.set(str(path))
        self.keep.set(False)
        self.device_settings=DeviceSettings()
        self.migration=None
        self.backup=None
        self.reset_script_trust()
        self.note(f"导入 {path.name}")

        def work(report):
            from firmware import identify,input_file
            with ExitStack() as stack:
                selected=stack.enter_context(input_file(path))
                image=identify(selected,stack,report)
                workdir=None
                if image.root:
                    for base in (WORK_DIR,APP_DIR):
                        for prefix in ('ubi-packages-','ubi-netpkg-','ubi-deps-'):
                            for old in base.glob(prefix+'*'):
                                if old.is_dir():
                                    shutil.rmtree(old,ignore_errors=True)
                    safe=re.sub(r'[<>:"/\\|?*]+','_',path.stem).strip(' .') or 'firmware'
                    workdir=WORK_DIR/safe
                    if path.resolve().is_relative_to(workdir.resolve()):
                        workdir=WORK_DIR/(safe+'-work')
                    try:
                        if workdir.exists():
                            shutil.rmtree(workdir)
                        report(f'解包固件到工作目录：{workdir}')
                        from rootfs_workspace import unpack_workspace
                        unpack_workspace(image.root,workdir,report)
                        from wifi_support import ensure_wifi_firmware,set_mode,strip_wifi
                        from package_manager import rebuild as rebuild_rootfs
                        set_mode(wifi_mode)
                        if wifi_mode=="strip":
                            changed=strip_wifi(workdir,report)
                        else:
                            changed=ensure_wifi_firmware(image,workdir,PACKAGE_CACHE,report)
                        if changed:
                            image.root=rebuild_rootfs(image.root,workdir,report)
                            image.edited=True
                        report('工作目录准备完成')
                    except Exception as error:
                        report(f'工作目录解包失败：{error}')
                        workdir=None
                return stack.pop_all(),image,workdir
        def loaded(value):
            self.loaded(value)
            if then:
                self.root.after_idle(then)
        self.run("读取与校验中…",work,loaded)

    def firmware_source_label(self,release):
        release=release or {}
        description=release.get("DISTRIB_DESCRIPTION","") or ""
        ident=release.get("DISTRIB_ID","") or ""
        text=(ident+" "+description).lower()
        if "immortalwrt" in text:
            vendor="ImmortalWrt"
        elif "lede" in text:
            vendor="LEDE"
        elif "fanchm" in text:
            vendor="FanchmWrt"
        elif "openwrt" in text:
            vendor="OpenWrt"
        elif ident:
            vendor=ident
        else:
            vendor="未知/第三方 OpenWrt"
        version=release.get("DISTRIB_RELEASE","") or ""
        revision=release.get("DISTRIB_REVISION","") or ""
        target=release.get("DISTRIB_TARGET","") or ""
        arch=release.get("DISTRIB_ARCH","") or ""
        parts=[vendor]
        if version:
            parts[-1]+=" "+version
        if revision and revision not in version:
            parts[-1]+=" ("+revision+")"
        if target:
            parts.append(target)
        if arch:
            parts.append(arch)
        return " · ".join(parts)

    def loaded(self,value):
        self.stack,self.image,workdir=value
        self.work_dir=workdir
        if workdir and (workdir/'rootfs').is_dir():
            self.package_workspace=workdir
        image=self.image
        self.source_stat=self.source.stat()
        source_label=self.firmware_source_label(image.release)
        from luci_repair import detect_family
        rootfs_path=(workdir/'rootfs') if workdir else None
        self.firmware_family=detect_family(image.release,rootfs_path)
        self.target_arch=(image.release or {}).get("DISTRIB_ARCH","")
        self.target_kernel=""
        if rootfs_path is not None:
            try:
                from package_manager import read_status,parse_status
                _,status_text=read_status(workdir)
                for row in parse_status(status_text):
                    if row.get("Package")=="kernel":
                        self.target_kernel=row.get("Version","")
                        break
            except Exception:
                pass
        if self.firmware_family=="fanchmwrt" and "fanchm" not in source_label.lower():
            source_label="FanchmWrt · "+source_label
        wifi_label="未知"
        try:
            from wifi_support import detect_wifi_driver,wifi_driver_label
            if rootfs_path is not None:
                driver,evidence=detect_wifi_driver(rootfs_path)
                wifi_label=wifi_driver_label(driver)
                if evidence:
                    self.note(f"Wi-Fi 驱动：{wifi_label}（依据：{evidence}）")
        except Exception:
            pass
        self.device_base=f"{image.description()}    固件源：{source_label}    Wi-Fi 驱动：{wifi_label}"
        self.storage_key=None
        self.storage=self.detect_storage()
        self.update_device_text()
        self.note(f"固件源：{source_label}")
        if self.storage:
            self.note(f"闪存类型：{self.flash_label()}")
        suffix=image.output_suffix()
        if image.can_customize():
            self.target_text.set("沿用源设备升级格式  →  sysupgrade.bin")
        elif suffix=="-factory.bin":
            self.target_text.set("高通 Qualcomm  →  factory.bin")
        elif suffix:
            self.target_text.set("原样导出固件 · 自定义配置单独导出")
        else:
            self.target_text.set("配置预览 · 独立配置包 · 卷导出")
        if image.ubi:
            for name,volume in image.ubi.volumes.items():
                kind={"kernel":"FIT","rootfs":"SquashFS","rootfs_data":"UBIFS"}.get(name,"数据")
                self.volumes.insert("","end",iid=name,values=(volume.ident,name,kind,len(volume.entries)))
            self.tabs.select(0)
        elif image.gpt:
            for part in image.gpt:
                self.volumes.insert("","end",iid=f"gpt{part.index}",
                                    values=(part.index,part.name or f"分区{part.index}","GPT",
                                            f"{part.size/1024**2:.1f} MiB"))
            self.tabs.select(0)
        self.note("识别完成：" + image.description())
        try:
            from wifi_support import detect_cpu, detect_wifi
            cpu = detect_cpu(kernel=image.kernel, release=image.release)
            wifi = detect_wifi(kernel=image.kernel, cpu=cpu)
            if cpu:
                self.note(f"CPU：{cpu.upper()}；Wi-Fi：{', '.join(item.upper() for item in wifi) or '未标注'}")
        except Exception:
            pass
        self.status.set("离线结构校验通过")
        self.load_installed_packages()
        if not self.test:
            self.root.after(200,self.refresh_mirror)
        if self.test and self.test[3] in ("apply-migration","workspace"):
            self.root.after_idle(self.after_test_load)
            return
        if self.test:
            self.keep.set(self.test[1])
            if self.test[3]=="custom":
                from customize import Options
                from firmware import read_preview
                def work(report):
                    return read_preview(image,None,report)
                def tested(preview):
                    self.sync_controls()
                    assert self.custom_button.instate(("!disabled",))
                    assert image.can_customize()
                    self.test[2].with_suffix(".preview").write_text(
                        str((preview["address"],preview["hostname"],len(preview["aps"]))), encoding="utf-8")
                    self.options=Options(address="192.168.77.1", hostname="test-router",
                                         wifi_key="test-wireless-2026", secure_open=True,
                                         display="UBI Test Build", banner_mode="hide")
                    self.export_to(self.test[0])
                self.root.after_idle(lambda:self.run("正在读取固件配置…",work,tested))
                return
            self.export_to(self.test[0])

    def reset_script_trust(self):
        if self.options and self.options.trust_scripts:
            self.options=replace(self.options, trust_scripts=False)

    def custom_dialog(self):
        image, backup = self.image, self.backup
        if image is None:
            self.show_custom_dialog(dict(address="", mask="", wifi_key="", hostname="",
                                         display="", banner="", aps=(), generated=()))
            return
        def work(report):
            from firmware import read_preview
            return read_preview(image, backup, report)
        self.run("正在读取固件配置…", work, self.show_custom_dialog)

    def show_custom_dialog(self, preview):
        from customize import Options
        dialog=tk.Toplevel(self.root)
        dialog.title("固件自定义设置")
        dialog.transient(self.root)
        dialog.resizable(True, True)
        form=ttk.Frame(dialog,padding=16)
        form.pack(fill="both",expand=True)
        form.columnconfigure(1,weight=1)
        fields={}
        baseline = {key: preview[key] for key in ("address","mask","wifi_key","hostname","display")}
        values=(
            ("address","后台 LAN IPv4"),
            ("mask","子网掩码（留空 /24）"),
            ("wifi_key","批量 Wi-Fi 密码"),
            ("ssids","指定 SSID（每行一个）"),
            ("hostname","设备主机名"),
            ("display","固件显示名"),
            ("filename","导出文件名前缀"),
        )
        for row,(key,label) in enumerate(values):
            ttk.Label(form,text=label).grid(row=row,column=0,sticky="nw",pady=4,padx=(0,12))
            if key=="ssids":
                field=tk.Text(form,width=36,height=3)
                field.grid(row=row,column=1,sticky="ew",pady=4)
                fields[key]=field
            else:
                variable=tk.StringVar()
                ttk.Entry(form,textvariable=variable,width=43,show="*" if key=="wifi_key" else "").grid(row=row,column=1,sticky="ew",pady=4)
                fields[key]=variable
        aps = preview["aps"]
        names = "、".join(f"{name} ({'开放' if encryption=='none' else encryption})" for name,encryption,_ in aps)
        hint = "SSID 留空时应用到全部匹配的 AP。"
        if names:
            hint += "\n已读取：" + names[:240]
        else:
            hint += "\n若 SSID 在首次启动时生成，请留空以批量设置密码。"
        if preview["generated"]:
            hint += "\n首启脚本默认值：" + "、".join(preview["generated"])
        ttk.Label(form,text=hint,wraplength=370).grid(row=7,column=1,sticky="w")
        secure=tk.BooleanVar()
        ttk.Checkbutton(form,text="为匹配的开放 AP 启用 WPA2",variable=secure).grid(row=8,column=1,sticky="w",pady=3)
        ttk.Label(form,text="SSH Banner").grid(row=9,column=0,sticky="w")
        modes={"保留":"keep","自定义":"custom","隐藏":"hide"}
        mode=tk.StringVar()
        ttk.Combobox(form,textvariable=mode,values=list(modes),state="readonly").grid(row=9,column=1,sticky="ew",pady=4)
        banner=tk.Text(form,width=36,height=4)
        banner.grid(row=10,column=1,sticky="ew",pady=4)
        password=tk.BooleanVar()
        scripts=tk.BooleanVar()
        ttk.Checkbutton(form,text="迁移备份中的 root 登录密码",variable=password).grid(row=11,column=0,columnspan=2,sticky="w")
        ttk.Checkbutton(form,text="允许执行可信配置包内的首次启动脚本",variable=scripts).grid(row=12,column=0,columnspan=2,sticky="w")
        if self.image and self.image.signed and self.image.can_customize():
            ttk.Label(form,text="自定义导出会重建校验并去掉原签名。",wraplength=370).grid(row=13,column=1,sticky="w")
        notice=tk.StringVar(value="应用后会自动保存。预设中自定义的 Wi-Fi 密码以明文保存。")
        ttk.Label(form,textvariable=notice,wraplength=470).grid(row=14,column=0,columnspan=2,sticky="w",pady=(8,0))

        def fill(preset, *, defaults=False):
            nonlocal initial
            initial=preset.options
            for key,source_value in baseline.items():
                fields[key].set(getattr(initial,key) or source_value)
            fields["filename"].set(preset.filename)
            fields["ssids"].delete("1.0","end")
            fields["ssids"].insert("1.0","\n".join(initial.ssids))
            mode.set(next(label for label,value in modes.items() if value==initial.banner_mode))
            banner.delete("1.0","end")
            banner.insert("1.0",initial.banner if initial.banner_mode=="custom" else preview["banner"])
            secure.set((not aps or any(enc=="none" for _,enc,_ in aps)) if defaults else initial.secure_open)
            password.set(initial.root_password)
            scripts.set(initial.trust_scripts)

        def read_form():
            vals={key:var.get() for key,var in fields.items() if key!="ssids"}
            filename=vals.pop("filename").strip()
            selected=tuple(dict.fromkeys(line for line in fields["ssids"].get("1.0","end-1c").splitlines() if line.strip()))
            for key in ("hostname","display"):
                if not getattr(initial,key) and vals[key]==baseline[key]:
                    vals[key]=""
            if not vals["address"] or (not initial.address and
                    (vals["address"],vals["mask"])==(baseline["address"],baseline["mask"])):
                vals["address"],vals["mask"]="",""
            if not initial.wifi_key and vals["wifi_key"]==baseline["wifi_key"] and not selected:
                vals["wifi_key"]=""
            banner_text=banner.get("1.0","end-1c")
            banner_mode=modes[mode.get()]
            if banner_mode=="keep" and initial.banner_mode=="keep" and banner_text!=preview["banner"]:
                banner_mode="custom" if banner_text.strip() else "hide"
            return Preset(Options(**vals,ssids=selected,banner_mode=banner_mode,
                                  banner=banner_text if banner_mode=="custom" else "",
                                  root_password=password.get(),trust_scripts=scripts.get(),
                                  secure_open=secure.get()), filename)

        def import_preset():
            value=filedialog.askopenfilename(parent=dialog,title="导入自定义设置预设",filetypes=PRESET_FORMATS)
            if not value:
                return
            try:
                preset=Preset.read(Path(value))
            except (OSError, ValueError) as error:
                messagebox.showerror(APP,str(error),parent=dialog)
                return
            fill(preset)
            notice.set("预设已载入，可继续编辑。点击「应用并保存」用于打包。")

        def export_preset():
            try:
                preset=read_form()
                value=filedialog.asksaveasfilename(parent=dialog,title="导出自定义设置预设",
                    initialfile="repacker-settings.json",defaultextension=".json",filetypes=PRESET_FORMATS)
                if value:
                    preset.write(Path(value))
                    notice.set("已导出 JSON 预设。请妥善保管含 Wi-Fi 密码的文件。")
            except (OSError, ValueError) as error:
                messagebox.showerror(APP,str(error),parent=dialog)

        def reset_preset():
            fill(Preset(),defaults=True)
            notice.set("已恢复默认值。点击「应用并保存」更新上次设置。")

        def apply():
            try:
                preset=read_form()
            except ValueError as error:
                messagebox.showerror(APP,str(error),parent=dialog)
                return
            status="已应用并保存自定义设置"
            try:
                self.preset_path.parent.mkdir(parents=True,exist_ok=True)
                preset.write(self.preset_path)
            except OSError as error:
                status="自定义设置已应用，本次未能保存为预设"
                self.note(f"{status}。{error}")
            self.options,self.filename=preset.options,preset.filename
            self.sync_controls()
            self.status.set(status)
            dialog.destroy()

        initial=Options()
        fill(Preset(self.options or initial,self.filename),defaults=self.options is None)
        actions=ttk.Frame(form)
        actions.grid(row=15,column=0,columnspan=2,sticky="ew",pady=(8,0))
        for label,command in (("导入预设…",import_preset),("导出预设…",export_preset),("恢复默认",reset_preset)):
            ttk.Button(actions,text=label,command=command).pack(side="left",padx=(0,6))
        ttk.Button(actions,text="应用并保存",command=apply).pack(side="right")
        dialog.grab_set()

    def open_settings_hub(self):
        win=tk.Toplevel(self.root)
        win.title("设置")
        win.transient(self.root)
        frame=ttk.Frame(win,padding=14)
        frame.pack(fill="both",expand=True)
        ttk.Label(frame,text="自定义设置、设备型号与网络初始化脚本",style="Hint.TLabel").pack(anchor="w",pady=(0,8))
        for text,action in (("自定义设置…",self.custom_dialog),
                            ("DTS / 迁移…",self.open_dts),
                            ("设备与登录 / 型号…",self.open_device_settings),
                            ("网络初始化脚本 02_network…",self.open_network_script)):
            ttk.Button(frame,text=text,width=34,
                       command=lambda a=action:(win.destroy(),a())).pack(fill="x",pady=3)
        ttk.Button(frame,text="关闭",command=win.destroy).pack(anchor="e",pady=(8,0))
        win.grab_set()

    def open_device_settings(self):
        from device_settings_dialog import inspect, show

        image,migration=self.image,self.migration
        if image is None and migration is None:
            return
        def work(report):
            if migration:
                from firmware import fdt
                _,nodes=fdt(migration.dtb)
                target=migration.storage_image(nodes)
                return inspect(target,report,tree=migration.dtb),target
            return inspect(image,report),image
        self.run("读取设备树与分区布局…",work,lambda result:show(self,*result))

    def sync_tree_editors(self,origin,text,dtb):
        """Keep the FIT/FDT editor and the DTS migration editor on one tree."""
        self.synced_tree=(dtb,text)
        try:
            from dts_dialog import AppliedTree,CUSTOM_MODE
        except Exception:
            return
        other=self.dts_editor if origin is self.fit_editor else self.fit_editor
        if other is not None:
            other.override_tree=None
            other.set_text(text,dtb)
            if getattr(other,"source",None):
                other.mode.set(CUSTOM_MODE)
                other.applied=AppliedTree(text,dtb,(CUSTOM_MODE,None))
                other.show_summary(dtb)
            else:
                other.applied=AppliedTree(text,dtb,other.selection())
                other.show_summary(dtb)
            other.status.set("已与另一设备树窗口同步。")
        if origin is self.fit_editor:
            try:
                from device_tree import BoardImage,TreeMigration
                source=(self.dts_editor.source if self.dts_editor and self.dts_editor.source
                        else BoardImage.from_image(self.image))
                self.migration=TreeMigration(source,None,dtb,source.lan,source.wan,True)
                self.sync_controls()
            except Exception as error:
                self.note(f"同步 DTS 迁移失败：{error}")

    def open_kernel_fit(self):
        from dts_dialog import Editor
        from kernel_fit import KernelFit
        if self.fit_editor:
            self.fit_editor.reopen()
            return self.fit_editor
        editor=Editor(self)
        self.fit_editor=editor
        if self.image:
            kernel=self.image.kernel
            override=None
            if self.synced_tree:
                override=(self.synced_tree[1],self.synced_tree[0])
            elif self.migration is not None:
                from device_tree import dtc
                override=(dtc(self.migration.dtb,"dtb","dts").decode("utf-8"),self.migration.dtb)
            editor.run("读取源固件 kernel FIT…",lambda _:KernelFit.parse(kernel),
                       lambda fit:editor.use_fit(fit,self.source,override=override))
        return editor

    def open_dts(self,done=None):
        from dts_dialog import Editor
        from device_tree import BoardImage, dtc
        if self.image is None:
            messagebox.showinfo(APP,"请先导入固件。",parent=self.root)
            return
        if self.dts_editor:
            self.dts_editor.reopen()
            if done:
                done(self.dts_editor)
            return
        image=self.image
        def work(report):
            board=BoardImage.from_image(image)
            report("已提取 FIT 中的设备树。")
            if self.synced_tree:
                return board,self.synced_tree[1]
            if self.migration is not None:
                return board,dtc(self.migration.dtb,"dtb","dts").decode("utf-8")
            return board,dtc(board.fit.dtb,"dtb","dts").decode("utf-8")
        def loaded(pair):
            self.dts_editor=Editor(self,*pair,FORMATS)
            if self.synced_tree:
                from dts_dialog import AppliedTree,CUSTOM_MODE
                dtb,text=self.synced_tree
                self.dts_editor.mode.set(CUSTOM_MODE)
                self.dts_editor.set_text(text,dtb)
                self.dts_editor.applied=AppliedTree(text,dtb,(CUSTOM_MODE,None))
                self.dts_editor.show_summary(dtb)
            if done:
                self.root.after_idle(lambda:done(self.dts_editor))
        self.run("读取设备树…",work,loaded)

    def _read_network_script(self):
        from PySquashfsImage import SquashFsImage
        with SquashFsImage.from_bytes(self.image.root) as fs:
            node=fs.select("/etc/board.d/02_network")
            if node is None or not getattr(node,"is_file",False):
                return None
            return node.read_text(errors="replace")

    def apply_rootfs_files(self,files,report):
        """Apply rootfs file changes and keep the workspace manifest in sync.

        When the firmware has been unpacked to a workspace, the file is written
        there first and the whole rootfs is rebuilt from the workspace, so later
        package installs/rebuilds still match the imported image.  Otherwise the
        SquashFS is patched directly.
        """
        workspace=self.package_workspace
        if workspace and (Path(workspace)/"rootfs").is_dir():
            for rel,(data,_mode) in files.items():
                target=Path(workspace)/"rootfs"/rel
                target.parent.mkdir(parents=True,exist_ok=True)
                target.write_bytes(data)
            from package_manager import rebuild as rebuild_rootfs
            return rebuild_rootfs(self.image.root,workspace,report)
        import tempfile
        import squashfs_config as sq
        with tempfile.TemporaryDirectory(prefix=".ubi-files-",dir=str(WORK_DIR)) as folder:
            return sq.rebuild(self.image.root,files,Path(folder),report)

    def open_network_script(self):
        if not self.image or not self.image.root:
            messagebox.showinfo(APP,"请先导入含根文件系统的固件。",parent=self.root)
            return
        try:
            text=self._read_network_script()
        except Exception as error:
            messagebox.showerror(APP,f"读取 02_network 失败：{error}",parent=self.root)
            return
        if text is None:
            messagebox.showinfo(APP,"镜像里没有 /etc/board.d/02_network。",parent=self.root)
            return
        win=tk.Toplevel(self.root)
        win.title("网络初始化脚本  /etc/board.d/02_network")
        win.transient(self.root)
        win.geometry("900x620")
        frame=ttk.Frame(win,padding=12)
        frame.pack(fill="both",expand=True)
        frame.rowconfigure(1,weight=1)
        frame.columnconfigure(0,weight=1)
        ttk.Label(frame,text="修改板级网络初始化脚本；可保存到文件，或点“应用”后回主界面生成固件。",
                  style="Hint.TLabel").grid(row=0,column=0,sticky="w",pady=(0,6))
        editor=tk.Text(frame,wrap="none",font=("Consolas",10),undo=True)
        editor.grid(row=1,column=0,sticky="nsew")
        ys=ttk.Scrollbar(frame,orient="vertical",command=editor.yview)
        ys.grid(row=1,column=1,sticky="ns")
        editor.configure(yscrollcommand=ys.set)
        editor.insert("1.0",text)
        status=tk.StringVar(value="修改后点“应用”，再回主界面点“生成固件…”")
        ttk.Label(frame,textvariable=status,style="Hint.TLabel").grid(row=2,column=0,columnspan=2,sticky="w",pady=(6,0))
        bar=ttk.Frame(frame)
        bar.grid(row=3,column=0,columnspan=2,sticky="ew",pady=(6,0))

        def save_file():
            value=filedialog.asksaveasfilename(parent=win,title="保存 02_network",initialfile="02_network",
                                              defaultextension=".sh",filetypes=[("Shell 脚本","*.sh"),("所有文件","*.*")])
            if not value:
                return
            Path(value).write_text(editor.get("1.0","end-1c"),encoding="utf-8",newline="\n")
            status.set("已保存 "+value)

        def apply_only():
            content=editor.get("1.0","end-1c")
            if not content.strip():
                messagebox.showerror(APP,"02_network 不能为空。",parent=win)
                return
            def work(report):
                files={"etc/board.d/02_network":(content.encode("utf-8"),0o755)}
                root=self.apply_rootfs_files(files,report)
                return replace(self.image,root=root,edited=True)
            def done(image):
                self.image=image
                self.sync_controls()
                self.note("已应用 02_network；请点击主界面「生成固件…」完成打包")
                status.set("已应用，请回主界面点「生成固件…」")
                win.destroy()
            self.run("应用 02_network…",work,done)

        ttk.Button(bar,text="保存到文件…",command=save_file).pack(side="left")
        ttk.Button(bar,text="应用",command=apply_only,style="Action.TButton").pack(side="left",padx=(6,0))
        ttk.Button(bar,text="关闭",command=win.destroy).pack(side="right")
        win.grab_set()

    def pick_unpack(self):
        parent=filedialog.askdirectory(parent=self.root,title="选择根文件系统工作目录的保存位置")
        if parent:
            base=Path(parent)/((self.source.stem[:65] or "firmware")+"-rootfs")
            destination=base
            number=2
            while destination.exists():
                destination=base.with_name(f"{base.name}-{number}")
                number+=1
            self.unpack_to(destination)

    def unpack_to(self,destination,done=None):
        image=self.image
        def work(report):
            from rootfs_workspace import unpack_workspace
            from kernel_workspace import export_kernel
            from overlay_workspace import export_overlay
            path=unpack_workspace(image.root,destination,report)
            export_kernel(image,path,report)
            export_overlay(image,path,report)
            return path
        def unpacked(path):
            self.status.set("已解包。编辑 rootfs 后，从工作目录二次打包。")
            self.note(f"工作目录：{path}")
            if done:
                self.root.after_idle(lambda:done(path))
            else:
                os.startfile(path/"rootfs")
        self.run("解包根文件系统…",work,unpacked)

    def pick_workspace(self):
        if not self.ready_to_export(self.pick_workspace,workspace=True):
            return
        directory=filedialog.askdirectory(parent=self.root,title="选择工作目录（含 rootfs 和 rootfs-project.json）")
        if directory:
            path=Path(directory)
            if path.name=="rootfs" and (path.parent/"rootfs-project.json").is_file():
                path=path.parent
            self.pick_output(workspace=path)

    def ready_to_export(self,then,*,workspace=False,parent=None):
        if self.running:
            return False
        if self.image is None:
            self.pick_image(then=then)
            return False
        if self.migration:
            return True
        if self.image.restriction:
            if not messagebox.askyesno(APP,
                    self.image.restriction+"\n\n仍要写入自定义设置/安装包并生成固件？",
                    parent=parent or self.root):
                return False
            self.force_export=True
            return True
        suffix=self.image.output_suffix()
        if suffix and (not workspace or suffix in ("-factory.bin","-ubi.bin") or self.image.can_customize()):
            return True
        reason=self.image.restriction or "无法确认源固件的输出封装。"
        self.status.set("当前源固件不支持此打包方式")
        self.note(reason)
        messagebox.showinfo(APP,reason,parent=parent or self.root)
        return False

    def pick_output(self,workspace=None,*,editor=None):
        parent=editor or self.root
        if not self.ready_to_export(lambda:self.pick_output(workspace=workspace,editor=editor),
                                    workspace=workspace is not None,parent=parent):
            return
        customized=self.options and self.options.active()
        package_only=bool(self.package_modified and not self.image.can_embed_config())
        if package_only:
            customized=False
            self.keep.set(False)
        suffix="-sysupgrade.bin" if self.migration else self.image.output_suffix()
        editable=bool(self.migration or self.image.can_embed_config())
        factory=suffix=="-factory.bin"
        raw_ubi=suffix=="-ubi.bin"
        if not editable and not raw_ubi and not package_only and not self.force_export and (customized or (self.keep.get() and not factory)):
            reason=self.image.restriction or "当前固件格式无法内置自定义配置。"
            messagebox.showinfo(APP,reason+"\n\n请改用支持写入配置的固件格式。",parent=parent)
            return
        if self.keep.get() and not (self.image.overlay_present() or self.image.embedded_config):
            messagebox.showinfo(APP,"此镜像没有可用的配置。",parent=parent)
            return
        label="-edited" if workspace else "-dts" if self.migration else "-with-config" if editable and (self.keep.get() or customized) else "-rebuilt"
        from firmware import output_name
        value=filedialog.asksaveasfilename(parent=parent,title="保存固件候选包",defaultextension=".bin",
                  initialfile=output_name(self.output_base_name(suffix),suffix),
                  confirmoverwrite=False,filetypes=[("固件 BIN","*.bin")])
        if not value:
            return
        chosen=Path(value)
        path=chosen.with_name(output_name(chosen.name,suffix))
        if path.resolve()==self.source.resolve():
            messagebox.showerror(APP,"请选择与源固件不同的输出文件。",parent=parent)
            return
        replace_existing=path.exists()
        if replace_existing:
            if not path.is_file():
                messagebox.showerror(APP,"输出路径已被目录占用，请更换文件名。",parent=parent)
                return
            if not messagebox.askyesno(APP,f"是否在复验通过后替换已有固件？\n\n{path}",parent=parent):
                return
        self.export_to(path,workspace=workspace,editor=editor,replace_existing=replace_existing,
                       package_only=package_only)

    def finalize_output_name(self,path,wifi_tag="",model="",flash="",nand_mb=0):
        path=Path(path)
        digest=hashlib.md5()
        with path.open('rb') as handle:
            for block in iter(lambda:handle.read(1024*1024),b''):
                digest.update(block)
        value=digest.hexdigest()
        tag=wifi_tag if wifi_tag in ("wifi","nowifi") else "wifi"
        if model:
            parts=[model,flash or "unknown"]
            if (flash or "")=="nand" and nand_mb:
                parts.append(f"{nand_mb}MB")
            low=path.name.lower()
            if "-factory.bin" in low:
                parts.append("factory")
            elif "-ubi.bin" in low:
                parts.append("ubi")
            parts.append(tag)
            name="-".join(parts+[value])+".bin"
        else:
            match=re.match(r'^(.*)-(?:nowifi|wifi)-[0-9a-fA-F]{32}$',path.stem)
            if match:
                stem=match.group(1)
            else:
                stem=re.sub(r'-(?:\[)?[0-9a-fA-F]{32}(?:\])?$','',path.stem)
            if stem.endswith("-"+tag):
                stem=stem[:-len(tag)-1]
            name=f'{stem}-{tag}-{value}{path.suffix}'
        target=path.with_name(name)
        if target!=path:
            if target.exists():
                target.unlink()
            path.rename(target)
        self.note(f'最终固件 MD5：{value}')
        return target

    def write_firmware_details(self,path,model=""):
        path=Path(path)
        rows=list(self.installed_packages)
        try:
            rootfs=Path(self.package_workspace)/"rootfs" if self.package_workspace else None
            status=rootfs/"usr/lib/opkg/status" if rootfs else None
            if status is not None and status.is_file():
                from package_manager import parse_status
                rows=parse_status(status.read_text(encoding="utf-8",errors="replace"))
        except Exception:
            pass
        packages=[]
        for row in rows:
            status=row.get("Status","")
            if status and "installed" not in status:
                continue
            name=row.get("Package","")
            if not name or not name.lower().startswith("luci-app"):
                continue
            version=row.get("Version","")
            packages.append(f"{name} {version}".strip())
        packages=sorted(dict.fromkeys(packages),key=str.casefold)
        digest=hashlib.md5()
        with path.open("rb") as handle:
            for block in iter(lambda:handle.read(1024*1024),b""):
                digest.update(block)
        size_kb=path.stat().st_size/1024
        lines=[
            f"固件名称：{path.name}",
            f"MD5：{digest.hexdigest().upper()}",
            f"固件大小：{size_kb:.2f} KB",
            f"适用路由器型号：{model or self.output_model_name()}",
            "",
            "已安装 luci-app 软件包：",
            *packages,
        ]
        directory=Path(self.work_dir) if self.work_dir else path.parent
        directory.mkdir(parents=True,exist_ok=True)
        target=directory/"固件明细.txt"
        target.write_text("\n".join(lines)+"\n",encoding="utf-8",newline="\n")
        self.note(f"固件明细已保存：{target}")
        return target

    def export_to(self,path,*,workspace=None,editor=None,done=None,replace_existing=False,package_only=False):
        image,keep,backup,source=self.image,self.keep.get(),self.backup,self.source
        old=self.source_stat
        options,device,migration=self.options,self.device_settings,self.migration
        if package_only:
            keep=False; backup=None; workspace=None
        self.maybe_refresh_storage()
        auto_nand=self.auto_nand_target()
        actual_size=len(self.image.root or b"")+len(self.image.kernel or b"")
        original_ubi=device.ubi or (self.image.capacity if self.storage=="nand" else 0)
        if original_ubi:
            original_mb=(original_ubi+1024**2-1)//1024**2
            threshold_mb=96 if original_mb==128 else original_mb*0.8
            if actual_size>threshold_mb*1024**2:
                target_mb=next((value for value in (128,256,512,1024,2048,4096)
                                if value>original_mb and actual_size<=value*1024**2*0.8),0)
                if not target_mb:
                    target_mb=next((value for value in (128,256,512,1024,2048,4096)
                                    if value>original_mb),4096)
                device=replace(device,ubi=target_mb*1024**2)
                self.note(
                    f"实际固件约 {actual_size/1024**2:.0f} MiB，超过原 UBI "
                    f"{original_mb} MiB 的 {threshold_mb:g} MiB 阈值，"
                    f"UBI 自动调整为 {target_mb} MiB")
        explicit_ubi=bool(device.ubi)
        explicit_nand=bool(device.nand)
        self.target_nand_mb=auto_nand or self.nand_capacity_mb()
        if explicit_ubi:
            peb=device.peb or (self.image.ubi.geometry.peb if self.image.ubi else 128*1024)
            start=0
            try:
                from firmware import fdt
                from device_settings import fixed_ubi
                dtb=self.active_dtb()
                ubi_path,partitions=fixed_ubi(fdt(dtb)[1])
                start=partitions[ubi_path][0]
            except Exception:
                pass
            needed_mb=(start+device.ubi+1024**2-1)//1024**2
            existing_nand=(device.nand+1024**2-1)//1024**2 if device.nand else 0
            wanted=max(needed_mb,auto_nand,existing_nand)
            capacity=next((value for value in (64,128,256,512,1024,2048,4096)
                           if value>=wanted),0)
            if capacity and (not device.nand or device.nand<wanted*1024**2):
                if device.nand:
                    self.note(f"目标 NAND {device.nand/1024**2:g} MiB 不足以容纳 UBI "
                              f"{device.ubi/1024**2:g} MiB，提升为 {capacity} MiB")
                device=replace(device,nand=capacity*1024**2,peb=peb)
            self.target_nand_mb=((device.nand+1024**2-1)//1024**2
                                 if device.nand else capacity or self.target_nand_mb)
            self.note(
                f"按 UBI 设置：{device.ubi/1024**2:g} MiB"
                f"{f'，目标 NAND {self.target_nand_mb} MiB' if self.target_nand_mb else ''}")
        elif explicit_nand:
            self.target_nand_mb=(device.nand+1024**2-1)//1024**2
            if not device.ubi:
                peb=device.peb or (self.image.ubi.geometry.peb if self.image.ubi else 128*1024)
                start=0
                try:
                    from firmware import fdt
                    from device_settings import fixed_ubi
                    dtb=self.active_dtb()
                    ubi_path,partitions=fixed_ubi(fdt(dtb)[1])
                    start=partitions[ubi_path][0]
                except Exception:
                    pass
                available=max(0,device.nand-start)
                derived=(available//peb)*peb
                if derived:
                    device=replace(device,ubi=derived)
                    self.note(f"目标 UBI 按 NAND 容量自动扩展为 {derived/1024**2:g} MiB")
            self.note(f"按 NAND 设置：{self.target_nand_mb} MiB")
        elif auto_nand:
            peb=device.peb or (self.image.ubi.geometry.peb if self.image.ubi else 128*1024)
            device=replace(device,nand=auto_nand*1024**2,ubi=0,peb=peb)
            needed=(len(self.image.root or b"")+len(self.image.kernel or b""))/1024**2
            self.note(f"固件约 {needed:.0f} MiB，自动调整 NAND 容量为 {auto_nand} MiB（UBI 自动铺满）")
        def work(report):
            from firmware import export,require
            stat=source.stat()
            require((stat.st_size,stat.st_mtime_ns)==(old.st_size,old.st_mtime_ns),"源文件发生变化，请重新导入。")
            require(path.resolve()!=source.resolve(),"请选择与源固件不同的输出文件。")
            if workspace:
                require(not path.resolve().is_relative_to((workspace/"rootfs").resolve()),
                        "请选择 rootfs 文件夹之外的固件输出位置。")
            return finalize(export(image,path,keep,backup,report,options,workspace=workspace,device=device,
                          migration=migration,replace_existing=replace_existing,force=self.force_export,
                          storage=self.storage))
        wifi_tag="nowifi" if self.wifi_mode.get()=="strip" else "wifi"
        output_model=self.output_model_name()
        output_flash=self.maybe_refresh_storage() or "unknown"
        def finalize(result):
            paths,embedded=result
            if paths:
                paths[0]=self.finalize_output_name(paths[0],wifi_tag,output_model,output_flash,
                                                   self.target_nand_mb)
                try:
                    self.write_firmware_details(paths[0],output_model)
                except Exception as error:
                    self.note(f"固件明细写入失败：{error}")
            return paths,embedded
        if editor is None:
            self.run("生成与复验中…",work,self.exported)
        else:
            def finished(result):
                editor.status.set(f"已生成 {path.name}，尚待实机验证。")
                if done:
                    editor.after_idle(done)
                else:
                    self.exported(result,parent=editor)
            editor.run("生成与复验中…",work,finished)

    def exported(self,value,*,parent=None):
        paths,embedded=value
        for file in paths:
            self.note(f"已保存 {file.name} · {file.stat().st_size/1024**2:.2f} MiB")
        self.status.set("已生成，尚待实机验证")
        if self.test:
            report=self.test[2]
            report.write_text("PASS\n"+"\n".join(str(p) for p in paths)+f"\nembedded={embedded}",encoding="utf-8")
            self.root.after(150,self.close)
            return
        lines=["生成完成，已通过离线检查。","实机升级与启动仍待验证。",""]
        lines.extend(file.name for file in paths)
        if embedded and (self.migration or self.image.can_customize()
                         or (self.image.factory_customize and self.options and self.options.active())):
            lines.extend(("","配置已写入 BIN，首次启动自动应用。","刷机时请取消 LuCI 的「保留设置」。"))
        elif embedded:
            lines.extend(("","原始 rootfs_data 已随 factory 保存。"))
        elif len(paths)>1:
            lines.extend(("","独立配置包可在同固件的 LuCI 后台恢复。"))
        messagebox.showinfo(APP,"\n".join(lines),parent=parent or self.root)
        if self.work_dir and Path(self.work_dir).is_dir():
            target=Path(self.work_dir)
            keep=messagebox.askyesno(APP,
                f"固件已生成。\n\n工作目录：\n{target}\n\n是否保留工作目录？\n\n是：保留\n否：清空工作目录",
                parent=parent or self.root)
            if keep:
                self.note(f"已保留工作目录：{target}")
            else:
                shutil.rmtree(target,ignore_errors=True)
                self.work_dir=None
                self.package_workspace=None
                self.note(f"已清空工作目录：{target}")

    def pick_volume(self):
        if not self.volumes.selection() or self.image is None:
            return
        selection=self.volumes.selection()[0]
        if self.image.gpt:
            part=next((item for item in self.image.gpt if f"gpt{item.index}"==selection),None)
            if part is None:
                return
            name=part.name or f"partition{part.index}"
            value=filedialog.asksaveasfilename(parent=self.root,title="导出 GPT 分区",initialfile=name+".bin",
                                              defaultextension=".bin",filetypes=[("分区镜像","*.bin")])
            if not value:
                return
            dest=Path(value)
            source=self.source
            def work(report):
                available=max(0,source.stat().st_size-part.offset)
                total=min(part.size,available)
                if total<=0:
                    raise ValueError("该分区数据不在文件内（可能只是 GPT 分区表）。")
                with source.open("rb") as handle, \
                        tempfile.TemporaryDirectory(prefix=".gptpart-",dir=dest.parent) as folder:
                    temporary=Path(folder)/"part.bin"
                    handle.seek(part.offset)
                    remaining=total
                    with temporary.open("wb") as out:
                        while remaining>0:
                            chunk=handle.read(min(1024**2,remaining))
                            if not chunk:
                                break
                            out.write(chunk)
                            remaining-=len(chunk)
                    if not temporary.stat().st_size:
                        raise ValueError("分区没有数据。")
                    temporary.rename(dest)
                return dest
            self.run("导出分区中…",work,lambda result:self.note("已导出分区 "+result.name))
            return
        if self.image.ubi is None:
            return
        name=selection
        value=filedialog.asksaveasfilename(parent=self.root,title="导出 UBI 逻辑卷",initialfile=name+".bin",defaultextension=".bin",
                                          filetypes=[("卷镜像","*.bin")])
        if not value:
            return
        dest=Path(value)
        image=self.image.ubi
        def work(report):
            with tempfile.TemporaryDirectory(prefix=".ubivol-",dir=dest.parent) as folder:
                temporary=Path(folder)/"volume.bin"
                with temporary.open("wb") as file:
                    image.write_volume(name,file)
                if not temporary.stat().st_size:
                    raise ValueError("所选卷没有已映射数据。")
                temporary.rename(dest)
            return dest
        self.run("导出卷中…",work,lambda result:self.note("已导出卷 "+result.name))

    def run(self,status,work,callback):
        self.generation+=1
        generation=self.generation
        cancel.reset()
        self.running=True
        self.callback=callback
        self.status.set(status)
        self.progress.configure(mode="indeterminate")
        self.progress.start(16)
        self.sync_controls()
        def worker():
            def log(line):
                self.queue.put(("log",line))
            tracker=DownloadTracker(
                lambda payload:self.queue.put(("progress",payload)))
            def progress(stage,phase,done,total,speed,
                         files_done=0,files_total=0,current=""):
                tracker.update(stage,phase,done,total,speed,
                               files_done,files_total,current)
            log.progress=progress
            try:
                result=work(log)
            except cancel.Cancelled:
                self.queue.put(("cancelled",generation))
            except (Exception,SystemExit) as error:
                self.queue.put(("error",generation,str(error),traceback.format_exc()))
            else:
                self.queue.put(("done",generation,result))
        Thread(target=worker,daemon=True).start()

    def show_download_progress(self,done,total,speed,files_done=0,files_total=0,phase="",current=""):
        self.progress.stop()
        self.progress.configure(mode="determinate")
        if total:
            self.progress.configure(maximum=max(1,total),value=min(done,total))
            percent=done*100/total
        elif files_total:
            self.progress.configure(maximum=max(1,files_total),value=files_done)
            percent=files_done*100/files_total
        else:
            percent=0.0
        text=f"{percent:.1f}%"
        if current:
            text+=f"  {current}"
        self.status.set(text)

    def force_stop(self):
        if not self.running:
            return
        self.generation+=1
        cancel.kill_all()
        self.running=False
        self.progress.stop()
        self.status.set("已强制结束当前操作")
        self.note("已强制结束当前操作（未完成的临时文件已丢弃）")
        self.sync_controls()

    def poll(self):
        try:
            while True:
                kind,*value=self.queue.get_nowait()
                if kind=="log":
                    self.note(value[0])
                    continue
                if kind=="progress":
                    self.show_download_progress(*value[0])
                    continue
                if kind in ("done","error","cancelled"):
                    if value[0]!=self.generation:
                        continue
                    value=value[1:]
                self.running=False
                self.progress.stop()
                if kind=="error":
                    self.note("失败："+value[0])
                    try:
                        with LOG.open("a",encoding="utf-8") as log:
                            log.write(value[1])
                    except OSError:
                        pass
                    if self.test:
                        self.test[2].write_text("FAIL\n"+value[1],encoding="utf-8")
                        self.root.after(100,self.close)
                    else:
                        self.status.set("操作失败，请查看日志")
                        messagebox.showerror(APP,value[0] or "无法处理该固件，请查看日志。",parent=self.root)
                elif kind=="cancelled":
                    self.status.set("已强制结束当前操作")
                    self.note("已强制结束当前操作（未完成的临时文件已丢弃）")
                else:
                    self.status.set("完成")
                    try:
                        self.callback(value[0])
                    except Exception:
                        self.callback_exception(*sys.exc_info())
                self.sync_controls()
        except Empty:
            pass
        self.root.after(70,self.poll)

    def close(self):
        if self.running:
            if not messagebox.askyesno(APP,"当前操作仍在进行。\n\n是否强制结束当前操作并退出？\n（未完成的临时文件会被丢弃）",parent=self.root):
                return
            self.force_stop()
        try:
            self.stack.close()
        except Exception:
            pass
        self.root.destroy()


def main():
    root=tk.Tk()
    app=Application(root)
    if len(sys.argv)==6 and sys.argv[1]=="--self-test-gui":
        _,_,source,dest,retain,report=sys.argv
        app.test=(Path(dest),retain=="keep",Path(report),retain)
        root.after(150,lambda:app.load(Path(source)))
    if len(sys.argv)==6 and sys.argv[1]=="--self-test-workspace":
        _,_,source,project,output,report=sys.argv
        project,output,report=map(Path,(project,output,report))
        app.test=(output,False,report,"workspace")
        def edit_and_repack(path):
            rootfs=path/"rootfs"
            (rootfs/"etc").mkdir(parents=True,exist_ok=True)
            (rootfs/"etc/uci-defaults").mkdir(parents=True,exist_ok=True)
            (rootfs/"etc/banner").write_bytes(b"Repacked from the local folder.\n")
            (rootfs/"etc/ubi-test-added").write_bytes(b"new local file\n")
            (rootfs/"etc/uci-defaults/00-ubi-test").write_bytes(b"#!/bin/sh\nexit 0\n")
            version=rootfs/"etc/openwrt_version"
            if version.exists():
                version.unlink()
            app.export_to(output,workspace=path)
        app.after_test_load=lambda:app.unpack_to(project,edit_and_repack)
        root.after(150,lambda:app.load(Path(source)))
    if len(sys.argv)==6 and sys.argv[1]=="--self-test-kernel":
        _,_,source,project,output,report=sys.argv
        project,output,report=map(Path,(project,output,report))
        app.test=(output,False,report,"workspace")
        def edit_kernel_and_repack(path):
            dts=path/"kernel"/"kernel.dts"
            text=dts.read_text(encoding="utf-8")
            dts.write_text(text.replace("\n/ {","\n/ {\n\tfull-test = \"1\";",1),
                           encoding="utf-8",newline="\n")
            app.export_to(output,workspace=path)
        app.after_test_load=lambda:app.unpack_to(project,edit_kernel_and_repack)
        root.after(150,lambda:app.load(Path(source)))
    if len(sys.argv) in (6,7) and sys.argv[1] in ("--self-test-fit","--self-test-apply-migration"):
        source,tree,output,report=map(Path,sys.argv[2:6])
        migration=sys.argv[1]=="--self-test-apply-migration"
        app.test=(output,False,report,"apply-migration" if migration else "fit")
        def test_editor(editor):
            if len(sys.argv)==7:
                editor.key_path=Path(sys.argv[6])
                editor.key_name.set("test")
            def completed():
                report.write_text("PASS",encoding="utf-8")
                root.after_idle(app.close)
            def saved():
                export=editor.export_candidate_to if migration else editor.export_fit_to
                export(output,completed)
            def applied():
                editor.close()
                def reopened(reopened_editor):
                    assert reopened_editor is editor and editor.has_applied_draft()
                    assert not output.exists() and not output.with_suffix(".dts").exists()
                    editor.save_tree_to(output.with_suffix(".dts"),"dts",lambda:root.after_idle(saved))
                if migration:
                    app.open_dts(reopened)
                else:
                    reopened(app.open_kernel_fit())
            def imported():
                root.after_idle(lambda:editor.apply_save(applied))
            if migration:
                editor.import_tree(tree,imported)
            else:
                editor.import_tree(tree,lambda:root.after_idle(lambda:editor.import_fit(source,imported)))
        def test():
            if migration:
                app.load(source)
            else:
                test_editor(app.open_kernel_fit())
        if migration:
            app.after_test_load=lambda:app.open_dts(test_editor)
        root.after(150,test)
    root.mainloop()


if __name__=="__main__":
    try:
        main()
    except Exception as error:
        startup_failure(error)
