from pathlib import Path
p=Path('app.py')
s=p.read_text(encoding='utf-8')
start=s.index('    def download_packages(self):')
end=s.index('    def show_package_download(self,result):')
new='''    ONLINE_DEFAULT = 'https://github.com/fw876/helloworld/releases/latest'

    def download_packages(self):
        if not self.image or not self.image.root:
            messagebox.showinfo(APP,'请先导入含 rootfs 的固件。',parent=self.root)
            return
        self.run('正在获取在线安装包…',
                 lambda report:self.fetch_packages_from_url(self.ONLINE_DEFAULT,report),
                 self.show_package_download)

    def fetch_packages_from_url(self,url,report):
        import html as html_module
        import urllib.parse
        url=url.strip()
        if not url:
            raise ValueError('请填写在线安装包地址')
        if '/releases/download/' in url and url.lower().endswith('.ipk'):
            name=urllib.parse.unquote(url.rsplit('/',1)[-1])
            report(f'在线安装包：{name}')
            return url,[(name,url)]
        tag=''
        if '/releases/tag/' in url:
            tag=url.split('/releases/tag/',1)[1].split('/')[0].split('?')[0]
        else:
            request=urllib.request.Request(url,headers={'User-Agent':'UBI-Firmware-Repacker'})
            with urllib.request.urlopen(request,timeout=30) as response:
                final=response.geturl()
            if '/releases/tag/' in final:
                tag=final.split('/releases/tag/',1)[1].split('/')[0].split('?')[0]
        if not tag:
            request=urllib.request.Request(
                'https://github.com/fw876/helloworld/releases/latest',
                headers={'User-Agent':'UBI-Firmware-Repacker'})
            with urllib.request.urlopen(request,timeout=30) as response:
                final=response.geturl()
            tag=final.rstrip('/').split('/')[-1]
        expanded=f'https://github.com/fw876/helloworld/releases/expanded_assets/{tag}'
        request=urllib.request.Request(expanded,headers={'User-Agent':'UBI-Firmware-Repacker'})
        with urllib.request.urlopen(request,timeout=30) as response:
            page=response.read().decode('utf-8','replace')
        links=[]
        for href in re.findall(r'href="(/fw876/helloworld/releases/download/[^"]+?\\.ipk)"',page):
            href=html_module.unescape(href)
            name=urllib.parse.unquote(href.rsplit('/',1)[-1])
            if name not in [item[0] for item in links]:
                links.append((name,'https://github.com'+href))
        if not links:
            raise ValueError('该地址没有找到 .ipk 文件')
        report(f'找到 {len(links)} 个在线安装包（{tag}）')
        return url,links

    def fetch_packages(self,report):
        return self.fetch_packages_from_url(self.ONLINE_DEFAULT,report)

'''
p.write_text(s[:start]+new+s[end:],encoding='utf-8',newline='\n')
print('ok')
