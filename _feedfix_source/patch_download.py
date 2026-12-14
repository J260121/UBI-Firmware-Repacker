from pathlib import Path
p=Path('opkg_feed.py')
s=p.read_text(encoding='utf-8')
head=s[:s.index('def download(')]
new='''def download(packages,temp,report):
    paths=[]
    temp=Path(temp); temp.mkdir(parents=True,exist_ok=True)
    for package in packages:
        target=temp/Path(package.filename).name
        if target.is_file() and target.stat().st_size>0:
            report(f'使用本地缓存 {target.name}')
            paths.append(target)
            continue
        report(f'下载依赖 {package.name}…')
        partial=target.with_suffix(target.suffix+'.part')
        with open_url(package.url,timeout=120) as response:
            with partial.open('wb') as out:
                while True:
                    chunk=response.read(1024*256)
                    if not chunk:
                        break
                    out.write(chunk)
        partial.replace(target)
        paths.append(target)
    return paths
'''
p.write_text(head+new,encoding='utf-8',newline='\n')
print('ok')
