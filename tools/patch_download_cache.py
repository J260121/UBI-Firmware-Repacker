from pathlib import Path

path = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse\_ubi62_source\app.py")
text = path.read_text(encoding="utf-8")
start = text.index("    def download_and_install(self,items,*,install_after,source_url=\"\"):")
end = text.index("    def delete_packages(self):", start)
new = '''    def download_and_install(self,items,*,source_url=""):
        from package_store import record_online
        cache=self.package_cache_dir()
        results=[]
        def work(report):
            for name,url,_ in items:
                report(f'在线下载 {name}…')
                temp=self.work_temp('netpkg-')
                target=temp/name
                partial=target.with_suffix(target.suffix+'.part')
                with open_url(url,timeout=120) as response, partial.open('wb') as out:
                    shutil.copyfileobj(response,out)
                partial.replace(target)
                from package_manager import validate_ipk
                fields=validate_ipk(target,self.target_arch,self.target_kernel,report)
                package=fields.get("Package")
                if not package:
                    raise ValueError(f'{name} 缺少 Package 字段')
                # Install directly from the temporary download.  No package
                # cache is kept and no local cached copy can be invoked later.
                result=self.install_package_job([target],report)
                results.append(result)
                record_online(cache,source_url or url,url,package,
                              fields.get("Version",""),fields.get("Architecture",""))
                report(f'已保存在线包记录：{package} ← {source_url or url}')
                shutil.rmtree(temp,ignore_errors=True)
            names=[]; deps=[]; unresolved=[]
            for result in results:
                names.extend(result[0]); deps.extend(result[1]); unresolved.extend(result[2])
            return names,deps,unresolved
        def done(result):
            self.clear_package_cache()
            self.packages_installed(result)
        self.run('下载并安装网络安装包…',work,done)

'''
path.write_text(text[:start] + new + text[end:], encoding="utf-8", newline="")
print("patched")
