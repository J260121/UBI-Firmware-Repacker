from pathlib import Path
p=Path('app.py')
s=p.read_text(encoding='utf-8')
start=s.index('    def fetch_packages_from_url(self,url,report):')
end=s.index('    def fetch_packages(self,report):')
new='''    def fetch_packages_from_url(self,url,report):
        import html as html_module
        import urllib.parse
        url=url.strip()
        if not url:
            raise ValueError('请填写在线安装包地址')
        if url.lower().endswith('.ipk'):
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
                request=urllib.request.Request(url.split('#',1)[0],
                    headers={'User-Agent':'UBI-Firmware-Repacker'})
                with urllib.request.urlopen(request,timeout=30) as response:
                    page=response.read().decode('utf-8','replace')
                    final=response.geturl()
                if '/releases/tag/' in final:
                    tag=final.split('/releases/tag/',1)[1].split('/')[0].split('?')[0]
                if not tag:
                    found=re.search(r'/releases/tag/([^"?#/]+)',page)
                    if found:
                        tag=found.group(1)
            if not tag:
                raise ValueError('无法从该地址识别 release 版本')
            expanded=f'https://github.com/{owner}/{repo}/releases/expanded_assets/{tag}'
            request=urllib.request.Request(expanded,
                headers={'User-Agent':'UBI-Firmware-Repacker'})
            with urllib.request.urlopen(request,timeout=30) as response:
                page=response.read().decode('utf-8','replace')
            links=[]
            pattern=re.compile(r'href="(/'+re.escape(owner)+r'/'+re.escape(repo)+
                               r'/releases/download/[^"]+?\\.ipk)"')
            for href in pattern.findall(page):
                href=html_module.unescape(href)
                name=urllib.parse.unquote(href.rsplit('/',1)[-1])
                if name not in [item[0] for item in links]:
                    links.append((name,'https://github.com'+href))
            if not links:
                raise ValueError(f'{owner}/{repo} 的 {tag} 没有 .ipk 文件')
            report(f'找到 {len(links)} 个在线安装包（{owner}/{repo} {tag}）')
            return url,links
        # 非 GitHub 地址：当作 HTML 页面解析其中的 .ipk 链接。
        request=urllib.request.Request(url,headers={'User-Agent':'UBI-Firmware-Repacker'})
        with urllib.request.urlopen(request,timeout=30) as response:
            page=response.read().decode('utf-8','replace')
            final=response.geturl()
        links=[]
        for href in re.findall(r'href="([^"]+?\\.ipk)"',page):
            absolute=urllib.parse.urljoin(final,html_module.unescape(href))
            name=urllib.parse.unquote(absolute.rsplit('/',1)[-1])
            if name not in [item[0] for item in links]:
                links.append((name,absolute))
        if not links:
            raise ValueError('该地址没有找到 .ipk 文件')
        report(f'找到 {len(links)} 个在线安装包')
        return url,links

'''
p.write_text(s[:start]+new+s[end:],encoding='utf-8',newline='\n')
print('ok')
