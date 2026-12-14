"""Device tree editing window for the repacker."""
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
import re
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import device_tree as dt
import firmware as fw
from kernel_fit import KernelFit, checked_tree, export_kernel, open_tree, save_file

SOURCE_MODE="参考源机型"
TARGET_MODE="参考目标机型"
CUSTOM_MODE="无参考 · 自定义 DTS / DTB"


@dataclass(frozen=True)
class AppliedTree:
    text: str
    dtb: bytes
    selection: tuple


class Editor(tk.Toplevel):
    def __init__(self, app, source=None, dts="", formats=()):
        super().__init__(app.root)
        self.app=app
        self.source=source
        self.formats=formats
        self.target=None
        self.loaded_text=dts
        self.loaded_dtb=source.fit.dtb if source else None
        self.kernel_fit=None
        self.fit_path=None
        self.key_path=None
        self.applied=None
        self.override_tree=None
        self.title("设备树（DTS）与同平台迁移" if source else "FIT / FDT 内核编辑")
        self.geometry(f"{min(970,self.winfo_screenwidth()-70)}x{min(720,self.winfo_screenheight()-90)}")
        self.minsize(620,490)
        self.transient(app.root)
        self.protocol("WM_DELETE_WINDOW",self.close)
        self.grab_set()
        self.busy=False

        frame=ttk.Frame(self,padding=12)
        frame.pack(fill="both",expand=True)
        frame.columnconfigure(0,weight=1)
        frame.rowconfigure(2,weight=1)
        toolbar=ttk.Frame(frame)
        toolbar.grid(row=0,column=0,sticky="ew",pady=(0,8))
        self.buttons=[]
        actions=(("选择参考固件…",self.pick_target),("导入 DTS / DTB…",self.pick_tree),
                 ("使用源设备树",lambda:self.use(source,dts))) if source else (
                 ("打开原 FIT…",self.pick_fit),("导入 DTS / DTB / FDT…",self.pick_tree),
                 ("恢复原 FDT",self.load_fit_tree))
        for title, action in actions:
            self.add_button(toolbar,title,action)
        reference_bar=ttk.Frame(frame)
        reference_bar.grid(row=1,column=0,sticky="ew",pady=(0,6))
        self.reference=tk.StringVar(value="")
        if source:
            self.mode=tk.StringVar(value=SOURCE_MODE)
            mode=ttk.Combobox(reference_bar,textvariable=self.mode,state="readonly",width=25,
                              values=(SOURCE_MODE,TARGET_MODE,CUSTOM_MODE))
            mode.pack(side="left",padx=(0,8))
            mode.bind("<<ComboboxSelected>>",self.mode_changed)
        ttk.Label(reference_bar,textvariable=self.reference,wraplength=530).pack(side="left")

        tabs=ttk.Notebook(frame)
        tabs.grid(row=2,column=0,sticky="nsew")
        self.editor=self.add_text(tabs,"编辑 DTS")
        self.editor.bind("<<Modified>>",self.edited)
        self.compare=self.add_text(tabs,"源 / 目标网口与分区" if source else "FIT 镜像")
        self.compare.configure(state="disabled")

        ports=ttk.Frame(frame)
        ports.columnconfigure(1,weight=1)
        if source:
            self.inputs=[mode]
        else:
            ports.grid(row=3,column=0,sticky="ew",pady=(10,0))
            self.selected_tree=tk.StringVar()
            self.key_name=tk.StringVar()
            self.key_label=tk.StringVar(value="未选择私钥")
            ttk.Label(ports,text="替换节点").grid(row=0,column=0,sticky="w")
            self.tree_box=ttk.Combobox(ports,textvariable=self.selected_tree,state="readonly")
            self.tree_box.grid(row=0,column=1,sticky="ew",padx=(6,12))
            ttk.Label(ports,text="签名密钥名").grid(row=0,column=2)
            key_entry=ttk.Entry(ports,textvariable=self.key_name,width=15)
            key_entry.grid(row=0,column=3,padx=(6,0))
            self.inputs=[self.tree_box,key_entry]
            keybar=ttk.Frame(ports)
            keybar.grid(row=1,column=0,columnspan=4,sticky="w",pady=(6,0))
            self.add_button(keybar,"选择 RSA 私钥…",self.pick_key)
            self.add_button(keybar,"清除私钥",self.clear_key)
            ttk.Label(keybar,textvariable=self.key_label).pack(side="left")
        self.progress=ttk.Progressbar(frame,mode="indeterminate")

        footer=ttk.Frame(frame)
        footer.grid(row=5,column=0,sticky="ew",pady=(10,0))
        self.status=tk.StringVar(value="打开原 FIT，或导入设备树后编辑和保存。")
        ttk.Label(frame,textvariable=self.status,wraplength=570).grid(row=6,column=0,sticky="w",pady=(6,0))
        self.apply_button=self.add_button(footer,"应用保存",self.apply_save)
        exports=ttk.Frame(footer)
        exports.pack(side="left",padx=(6,0))
        if not source:
            self.add_button(exports,"导出内核 FIT / BIN…",self.pick_kernel_output)
        self.add_button(exports,"导出 DTS…",lambda:self.save_tree("dts"))
        self.add_button(exports,"导出 DTB…",lambda:self.save_tree("dtb"))
        self.bind("<Control-s>",self.save_shortcut)
        for var in (self.selected_tree,) if not source else ():
            var.trace_add("write",lambda *_:self.update_applied_status())
        if source:
            self.use(source,dts)

    def add_button(self, parent, title, action, side="left"):
        button=ttk.Button(parent,text=title,command=action)
        button.pack(side=side,padx=(0,6))
        self.buttons.append(button)
        return button

    def add_text(self, tabs, title):
        frame=ttk.Frame(tabs)
        tabs.add(frame,text=title)
        frame.rowconfigure(0,weight=1)
        frame.columnconfigure(0,weight=1)
        text=tk.Text(frame,wrap="none",undo=True,font=("Consolas",10))
        text.grid(row=0,column=0,sticky="nsew")
        for orientation,cmd,set_cmd in (("vertical",text.yview,"yscrollcommand"),("horizontal",text.xview,"xscrollcommand")):
            scroll=ttk.Scrollbar(frame,orient=orientation,command=cmd)
            scroll.grid(row=int(orientation=="horizontal"),column=int(orientation=="vertical"),sticky="nsew")
            text.configure(**{set_cmd:scroll.set})
        return text

    def set_text(self, text, contents):
        self.editor.delete("1.0","end")
        self.editor.insert("1.0",text)
        self.editor.edit_reset()
        self.editor.edit_modified(False)
        self.loaded_text=text
        self.loaded_dtb=contents

    def draft(self):
        return self.editor.get("1.0","end-1c")

    def selection(self):
        if self.source:
            mode=self.mode.get()
            return mode,self.target if mode==TARGET_MODE else None
        return self.kernel_fit,self.selected_tree.get()

    def update_applied_status(self):
        if self.busy:
            return
        if self.has_applied_draft():
            self.status.set(self.applied_message())
        elif self.draft().strip():
            self.status.set("有尚未应用的修改。")

    def has_applied_draft(self):
        return (self.applied is not None and self.applied.text==self.draft()
                and self.applied.selection==self.selection())

    def applied_message(self):
        if self.source:
            return ("已应用。请回主界面点「生成固件…」完成打包。"
                    if self.app.migration else "已应用源设备树。")
        if not self.source and not self.kernel_fit:
            return "设备树已应用到当前会话。打开原 FIT 后即可导出内核。"
        return "已应用到当前会话。"

    def edited(self,_event):
        if self.editor.edit_modified():
            self.editor.edit_modified(False)
            self.update_applied_status()

    def save_shortcut(self,_event):
        if not self.busy:
            self.apply_save()
        return "break"

    def apply_save(self,done=None):
        text,selection=self.draft(),self.selection()
        def work(_):
            dtb=self.compiled(text)
            migration=None
            if self.source:
                mode,target=selection
                dt.require(mode!=TARGET_MODE or target is not None,"请先选择参考固件，或切换到无参考模式。")
                lan=target.lan if target is not None else self.source.lan
                wan=target.wan if target is not None else self.source.wan
                unchanged=(mode==SOURCE_MODE and self.source.image.output_suffix() and dtb==self.source.fit.dtb)
                if not unchanged:
                    migration=dt.TreeMigration(self.source,target,dtb,lan,wan,mode==CUSTOM_MODE)
            return dtb,migration
        def applied(result):
            dtb,migration=result
            self.applied=AppliedTree(text,dtb,selection)
            if self.source:
                self.app.migration=migration
                self.app.sync_controls()
            self.show_summary(dtb)
            self.app.note("已应用设备树修改到当前会话。")
            self.status.set(self.applied_message())
            sync=getattr(self.app,"sync_tree_editors",None)
            if sync:
                sync(self,text,dtb)
            if done:
                self.after_idle(done)
        self.run("正在编译并应用设备树…",work,applied)

    def use(self, board, text):
        if board is not self.source:
            self.target=board
        self.mode.set(TARGET_MODE if board is not self.source else SOURCE_MODE)
        self.set_text(text,board.fit.dtb)
        self.refresh_reference()
        self.show_summary(board.fit.dtb)
        self.status.set("同 SoC，候选导出时校验 NAND 和升级布局。" if board.soc and board.soc==self.source.soc
                        else "可编辑和导出设备树。候选固件要求相同 MediaTek SoC。")

    def show_summary(self,dtb):
        source=dt.summary(self.source.fit.dtb) if self.source else ""
        target=dt.summary(dtb)
        if source and dtb==self.source.fit.dtb:
            text="源设备树\n"+source
        else:
            text=(("源设备树\n"+source+"\n\n") if source else "")+"当前应用设备树\n"+target
        self.compare.configure(state="normal")
        self.compare.delete("1.0","end")
        self.compare.insert("1.0",text)
        self.compare.configure(state="disabled")

    def refresh_reference(self):
        mode=self.mode.get()
        if mode==TARGET_MODE:
            name=self.target.image.model if self.target else "尚未选择"
            self.reference.set(f"目标参考：{name}")
        elif mode==CUSTOM_MODE:
            self.reference.set("使用当前编辑区的 DTS / DTB")
        else:
            self.reference.set(f"源机型：{self.source.image.model}")

    def mode_changed(self,_event=None):
        self.refresh_reference()
        self.update_applied_status()

    def run(self, status, work, done):
        self.busy=True
        self.status.set(status)
        self.progress.grid(row=4,column=0,sticky="ew",pady=(8,0))
        self.progress.start(16)
        for widget in [*self.buttons,*self.inputs]:
            widget.state(("disabled",))
        self.editor.configure(state="disabled")
        def finish(result):
            try:
                self.editor.configure(state="normal")
                if result[0]:
                    done(result[1])
                else:
                    self.status.set("操作失败")
                    if self.app.test:
                        self.app.test[2].write_text("FAIL\n"+result[1],encoding="utf-8")
                        self.after_idle(self.app.close)
                    else:
                        messagebox.showerror("设备树",result[1],parent=self)
            finally:
                self.busy=False
                self.progress.stop()
                self.progress.grid_remove()
                for widget in [*self.buttons,*self.inputs]:
                    widget.state(("!disabled",))
                self.editor.configure(state="normal")
        def worker(report):
            try:
                return True,work(report)
            except (Exception,SystemExit) as error:
                report(f"设备树操作失败：{error}")
                return False,str(error)
        self.app.run(status,worker,finish)

    def pick_target(self):
        name=filedialog.askopenfilename(parent=self,title="选择目标机型的参考固件",filetypes=self.formats)
        if not name:
            return
        def work(report):
            with ExitStack() as stack:
                path=stack.enter_context(fw.input_file(Path(name)))
                board=dt.BoardImage.from_image(fw.identify(path,stack,report))
                # Candidate generation only needs the verified root, kernel and metadata.
                if board.image.ubi:
                    board.image.ubi=None
                return board,dt.dtc(board.fit.dtb,"dtb","dts").decode("utf-8")
        self.run("读取目标固件…",work,lambda pair:self.use(*pair))

    def pick_tree(self):
        name=filedialog.askopenfilename(parent=self,title="打开设备树",
                                        filetypes=[("设备树","*.dts *.dtb *.fdt"),("所有文件（包括无扩展名的 fdt）","*.*")])
        if not name:
            return
        self.import_tree(Path(name))

    def import_tree(self,path,done=None):
        def read(_):
            text,dtb=open_tree(path)
            if self.source and dtb is None:
                dtb=checked_tree(dt.dtc(text.encode("utf-8"),"dts","dtb"))
            return text,dtb
        def loaded(pair):
            self.set_text(*pair)
            if self.source and self.mode.get()==SOURCE_MODE:
                self.mode.set(CUSTOM_MODE)
                self.refresh_reference()
            self.status.set(f"已导入 {path.name}，可继续编辑或应用保存。")
            if done:
                done()
        self.run("读取设备树…",read,loaded)

    def save_tree(self, kind):
        reference=self.selection()[1] if self.source else None
        stem=(reference or self.source).board.replace(",","_") if self.source else (
              self.fit_path.stem if self.fit_path else "device-tree")
        if self.source and self.mode.get()==CUSTOM_MODE:
            stem="custom-device-tree"
        name=filedialog.asksaveasfilename(parent=self,title=f"保存 {kind.upper()}",defaultextension="."+kind,
            initialfile=stem+"."+kind,
            filetypes=[(kind.upper(),"*."+kind)])
        if not name:
            return
        self.save_tree_to(Path(name),kind)

    def save_tree_to(self,path,kind,done=None):
        text=self.editor.get("1.0","end-1c")
        def work(_):
            data=text.encode("utf-8") if kind=="dts" else self.compiled(text)
            dt.require(data.strip(),"请先导入或编辑设备树。")
            dt.require(not self.fit_path or path.resolve()!=self.fit_path.resolve(),"请保存到不同的文件。")
            save_file(path,data)
        def saved(_):
            self.status.set(f"已保存 {path.name}")
            if done:
                done()
        self.run("保存设备树…",work,saved)

    def compiled(self,text):
        dt.require(text.strip(),"请先导入或编辑设备树。")
        if self.applied and self.applied.text==text:
            return self.applied.dtb
        if self.loaded_dtb is not None and text==self.loaded_text:
            return self.loaded_dtb
        return checked_tree(dt.dtc(text.encode("utf-8"),"dts","dtb"))

    def pick_fit(self):
        name=filedialog.askopenfilename(parent=self,title="打开独立内核 FIT",
                                       filetypes=[("FIT 内核","*.fit *.itb *.bin"),("所有文件","*.*")])
        if name:
            self.import_fit(Path(name))

    def import_fit(self,path,done=None):
        def loaded(fit):
            self.use_fit(fit,path)
            if done:
                self.after_idle(done)
        self.run("解析原 FIT…",lambda _:KernelFit.open(path),loaded)

    def use_fit(self,fit,path=None,override=None):
        self.kernel_fit=fit
        self.fit_path=path
        self.override_tree=override
        self.tree_box.configure(values=fit.trees)
        self.selected_tree.set(fit.default_tree)
        self.compare.configure(state="normal")
        self.compare.delete("1.0","end")
        self.compare.insert("1.0","\n".join(f"{name}   {dt.value(props,'type')}   {len(data):,} B"
                                            for name,(props,data) in fit.images.items()))
        self.compare.configure(state="disabled")
        self.reference.set(f"原 FIT  {path.name if path else '源固件 kernel 卷'}")
        if not self.editor.get("1.0","end-1c").strip():
            self.after_idle(lambda:self.load_fit_tree(self.apply_override))
        else:
            self.status.set("已解析 FIT。导出将把当前编辑区写入所选节点。")

    def apply_override(self):
        if not self.override_tree:
            return
        text,dtb=self.override_tree
        self.set_text(text,dtb)
        self.applied=AppliedTree(text,dtb,self.selection())
        self.show_summary(dtb)
        self.status.set("已同步 DTS / 迁移窗口的设备树。")

    def load_fit_tree(self,done=None):
        if self.busy or not self.kernel_fit:
            return
        name=self.selected_tree.get()
        def work(_):
            data=self.kernel_fit.tree(name)
            return dt.dtc(data,"dtb","dts").decode("utf-8"),data
        def loaded(pair):
            self.set_text(*pair)
            self.status.set(f"已载入原 FIT 的 {name}。")
            if done:
                self.after_idle(done)
        self.run("读取原 FDT…",work,loaded)

    def pick_key(self):
        name=filedialog.askopenfilename(parent=self,title="选择本机 RSA PEM 私钥",
                                       filetypes=[("PEM 私钥","*.pem *.key"),("所有文件","*.*")])
        if name:
            self.key_path=Path(name)
            self.key_label.set(self.key_path.name)
            if not self.key_name.get():
                self.key_name.set(self.key_path.stem)

    def clear_key(self):
        self.key_path=None
        self.key_label.set("未选择私钥")

    def pick_kernel_output(self):
        if not self.kernel_fit:
            messagebox.showinfo("FIT / FDT","请先打开原 FIT。",parent=self)
            return
        name=filedialog.asksaveasfilename(parent=self,title="保存重建后的独立内核",
            defaultextension=".fit",initialfile="modified-kernel.fit",
            filetypes=[("FIT 内核","*.fit"),("BIN 内核","*.bin"),("ITB 内核","*.itb")])
        if name:
            self.export_fit_to(Path(name))

    def export_fit_to(self,path,done=None):
        if not self.has_applied_draft():
            self.apply_save(lambda:self.export_fit_to(path,done))
            return
        dtb=self.applied.dtb
        fit,name=self.kernel_fit,self.selected_tree.get()
        key,key_name=self.key_path,self.key_name.get().strip()
        def work(report):
            dt.require(fit is not None,"请先打开原 FIT。")
            dt.require(not self.fit_path or path.resolve()!=self.fit_path.resolve(),"请选择与原 FIT 不同的输出文件。")
            dt.require(key is None or path.resolve()!=key.resolve(),"请选择与私钥不同的输出文件。")
            return export_kernel(fit,name,dtb,path,report,key_path=key,key_name=key_name)
        def exported(output):
            self.status.set(f"已导出 {output.name}，通过离线复验。")
            if done:
                done()
        self.run("重建和复验内核 FIT…",work,exported)

    def pick_candidate(self):
        if not self.has_applied_draft():
            self.apply_save(self.pick_candidate)
            return
        self.app.pick_output(editor=self)

    def export_candidate_to(self,path,done=None):
        if not self.has_applied_draft():
            self.apply_save(lambda:self.export_candidate_to(path,done))
            return
        self.app.export_to(path,editor=self,done=done)

    def reopen(self):
        self.deiconify()
        self.lift()
        self.grab_set()
        self.editor.focus_set()

    def close(self):
        if not self.busy:
            self.grab_release()
            self.withdraw()
