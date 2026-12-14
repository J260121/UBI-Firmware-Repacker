from pathlib import Path
p=Path('app.py')
s=p.read_text(encoding='utf-8')
marker='    def add_packages(self):'
method='''    def install_dependencies(self,names,report):
        from package_manager import missing_dependencies,parse_status,read_status
        missing=missing_dependencies(self.package_workspace,names)
        if not missing:
            return False
        shown='、'.join(missing[:12])+('…' if len(missing)>12 else '')
        if not messagebox.askyesno(APP,
                f'以下依赖尚未安装：\\n\\n{shown}\\n\\n是否从固件软件源下载并安装？',
                parent=self.root):
            return False
        def work(progress):
            from PySquashfsImage import SquashFsImage
            with SquashFsImage.from_bytes(self.image.root) as fs:
                node=fs.select('/etc/opkg/distfeeds.conf')
                if node is None:
                    raise ValueError('固件没有 /etc/opkg/distfeeds.conf')
                feeds_text=node.read_text(errors='replace')
            import opkg_feed
            feeds=opkg_feed.feed_urls(feeds_text)
            arch=(self.image.release or {}).get('DISTRIB_ARCH','')
            index=opkg_feed.load_index(feeds,arch,progress)
            _,status_text=read_status(self.package_workspace)
            installed=set()
            for row in parse_status(status_text):
                installed.add(row.get('Package',''))
                for provide in row.get('Provides','').split(','):
                    provide=provide.split('(')[0].strip()
                    if provide:
                        installed.add(provide)
            packages,unresolved=opkg_feed.resolve(index,installed,missing)
            if unresolved:
                progress('软件源中仍未找到：'+'、'.join(unresolved[:20]))
            if not packages:
                progress('没有可下载的依赖包')
                return []
            temp=Path(tempfile.mkdtemp(prefix='ubi-deps-'))
            paths=opkg_feed.download(packages,temp,progress)
            from package_manager import install_ipk
            installed_names=[]
            for path in paths:
                installed_names.append(install_ipk(self.package_workspace,path,progress))
            progress('已安装依赖：'+'、'.join(installed_names))
            shutil.rmtree(temp,ignore_errors=True)
            return installed_names
        def done(installed_names):
            self.rebuild_package_workspace()
            self.note('依赖安装完成：'+'、'.join(installed_names))
            messagebox.showinfo(APP,'依赖已安装并重建 rootfs。\\n请继续生成固件。',parent=self.root)
        self.run('下载并安装依赖…',work,done)
        return True

'''
if 'def install_dependencies' not in s:
    s=s.replace(marker,method+marker,1)
# add_packages: only rebuild if dependency task not started
s=s.replace("""            names=[]
            for value in values:
                names.append(install_ipk(self.package_workspace,value,self.note))
            self.rebuild_package_workspace()""","""            names=[]
            for value in values:
                names.append(install_ipk(self.package_workspace,value,self.note))
            if not self.install_dependencies(names,self.note):
                self.rebuild_package_workspace()""")
# online done: only rebuild if dependency task not started
s=s.replace("""                    names=[]
                    for path in saved:
                        names.append(install_ipk(self.package_workspace,path,self.note))
                    self.install_dependencies(names,self.note)
                    self.rebuild_package_workspace()""","""                    names=[]
                    for path in saved:
                        names.append(install_ipk(self.package_workspace,path,self.note))
                    if not self.install_dependencies(names,self.note):
                        self.rebuild_package_workspace()""")
p.write_text(s,encoding='utf-8',newline='\n')
print('ok')
