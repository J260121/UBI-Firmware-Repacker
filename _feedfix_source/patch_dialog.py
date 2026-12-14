from pathlib import Path
p=Path('app.py')
s=p.read_text(encoding='utf-8')
start=s.index('    def show_package_download(self,result):')
end=s.index('    def download_and_install(self,items,*,install_after):')
new='''    def show_package_download(self,result):
        source_url,links=result
        arch=(self.image.release or {}).get('DISTRIB_ARCH','') if self.image.release else ''
        win=tk.Toplevel(self.root)
        win.title('在线安装包')
        win.transient(self.root)
        win.geometry('820x560')
        frame=ttk.Frame(win,padding=12)
        frame.pack(fill='both',expand=True)
        frame.rowconfigure(2,weight=1)
        frame.columnconfigure(1,weight=1)
        ttk.Label(frame,text='地址').grid(row=0,column=0,sticky='w',padx=(0,6))
        url_var=tk.StringVar(value=source_url)
        entry=ttk.Entry(frame,textvariable=url_var)
        entry.grid(row=0,column=1,sticky='ew')
        ttk.Button(frame,text='加载',command=lambda:load_url()).grid(row=0,column=2,padx=(6,0))
        hint=ttk.Label(frame,text='可填写 releases 地址或单个 .ipk 下载地址。',
                       style='Hint.TLabel')
        hint.grid(row=1,column=0,columnspan=3,sticky='w',pady=(4,6))
        tree=ttk.Treeview(frame,columns=('name','arch'),show='headings',selectmode='extended')
        tree.heading('name',text='安装包')
        tree.heading('arch',text='架构')
        tree.column('name',width=600,anchor='w')
        tree.column('arch',width=160,anchor='center')
        tree.grid(row=2,column=0,columnspan=2,sticky='nsew')
        scroll=ttk.Scrollbar(frame,orient='vertical',command=tree.yview)
        scroll.grid(row=2,column=2,sticky='ns')
        tree.configure(yscrollcommand=scroll.set)
        by_iid={}
        def populate(new_links):
            tree.delete(*tree.get_children())
            by_iid.clear()
            for name,url in new_links:
                if name.endswith('_all.ipk'):
                    item_arch='all'
                elif arch and name.endswith(f'_{arch}.ipk'):
                    item_arch=arch
                else:
                    item_arch='其他架构'
                iid=tree.insert('','end',values=(name,item_arch))
                by_iid[iid]=(name,url,item_arch)
            hint.configure(text=f'共 {len(new_links)} 个 .ipk；请手动选择。当前架构：{arch or "未知"}')
        populate(links)
        def load_url():
            value=url_var.get().strip()
            if not value:
                return
            win.config(cursor='watch'); win.update_idletasks()
            try:
                _,new_links=self.fetch_packages_from_url(value,self.note)
                populate(new_links)
            except Exception as error:
                messagebox.showerror(APP,f'加载在线安装包失败：{error}',parent=win)
            finally:
                win.config(cursor='')
        bar=ttk.Frame(frame)
        bar.grid(row=3,column=0,columnspan=3,sticky='ew',pady=(8,0))
        def selected():
            return [by_iid[i] for i in tree.selection()]
        def install():
            items=selected()
            if not items:
                messagebox.showinfo(APP,'请先手动选择要下载的安装包。',parent=win)
                return
            win.destroy()
            self.download_and_install(items,install_after=True)
        def save_only():
            items=selected()
            if not items:
                messagebox.showinfo(APP,'请先手动选择要下载的安装包。',parent=win)
                return
            win.destroy()
            self.download_and_install(items,install_after=False)
        ttk.Button(bar,text='下载并安装',command=install,style='Action.TButton').pack(side='left')
        ttk.Button(bar,text='仅下载',command=save_only).pack(side='left',padx=(6,0))
        ttk.Button(bar,text='取消',command=win.destroy).pack(side='right')
        ttk.Label(frame,text='选中的包才会下载；可选择下载并安装或仅下载。',
                  foreground='#255775').grid(row=4,column=0,columnspan=3,sticky='w',pady=(6,0))
        win.grab_set()

'''
p.write_text(s[:start]+new+s[end:],encoding='utf-8',newline='\n')
print('ok')
