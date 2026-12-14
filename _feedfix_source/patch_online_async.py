from pathlib import Path
p=Path('app.py')
s=p.read_text(encoding='utf-8')
old="""            if not install_after:
                return saved
            self.ensure_package_workspace()
            from package_manager import install_ipk
            for path in saved:
                install_ipk(self.package_workspace,path,report)
            self.rebuild_package_workspace()
            return saved
        def done(value):
            if install_after:
                self.note(f'已下载并安装 {len(saved)} 个网络安装包')
                self.status.set(f'网络安装包已安装：{len(saved)} 个')
                messagebox.showinfo(APP,f'已下载并安装 {len(saved)} 个安装包。\\n请继续生成固件。',parent=self.root)
            else:"""
new="""            return saved
        def done(value):
            if install_after:
                try:
                    from package_manager import install_ipk
                    self.ensure_package_workspace()
                    names=[]
                    for path in saved:
                        names.append(install_ipk(self.package_workspace,path,self.note))
                    if not self.install_dependencies(names,self.note):
                        self.rebuild_package_workspace()
                    self.note(f'已下载并安装 {len(saved)} 个网络安装包')
                    self.status.set(f'网络安装包已安装：{len(saved)} 个')
                    if not self.running:
                        messagebox.showinfo(APP,f'已下载并安装 {len(saved)} 个安装包。\\n请继续生成固件。',parent=self.root)
                except Exception as error:
                    messagebox.showerror(APP,f'安装网络安装包失败：{error}',parent=self.root)
            else:"""
if old not in s:
    raise SystemExit('block not found')
s=s.replace(old,new,1)
p.write_text(s,encoding='utf-8',newline='\n')
print('ok')
