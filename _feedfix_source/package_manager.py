"""Installed opkg package inspection and basic ipk install/uninstall."""
from pathlib import Path
import base64
import hashlib
import io
import json
import os
import re
import shutil
import stat
import tarfile
import time

from rootfs_workspace import PLACEHOLDER, MANIFEST
import json


def _version_char(value):
    if value == "~":
        return -1
    if value.isdigit():
        return 0
    if value.isalpha():
        return ord(value)
    return ord(value) + 256


def _compare_version_part(left, right):
    i = j = 0
    while i < len(left) or j < len(right):
        diff = 0
        while ((i < len(left) and not left[i].isdigit()) or
               (j < len(right) and not right[j].isdigit())):
            a = _version_char(left[i]) if i < len(left) else 0
            b = _version_char(right[j]) if j < len(right) else 0
            if a != b:
                return a - b
            i += 1
            j += 1
        while i < len(left) and left[i] == "0":
            i += 1
        while j < len(right) and right[j] == "0":
            j += 1
        while i < len(left) and j < len(right) and left[i].isdigit() and right[j].isdigit():
            if diff == 0:
                diff = ord(left[i]) - ord(right[j])
            i += 1
            j += 1
        if i < len(left) and left[i].isdigit():
            return 1
        if j < len(right) and right[j].isdigit():
            return -1
        if diff:
            return diff
    return 0


def _split_version(value):
    value = (value or "").strip()
    epoch = 0
    if ":" in value:
        head, rest = value.split(":", 1)
        if head.isdigit():
            epoch = int(head)
            value = rest
    upstream, revision = value, ""
    if "-" in value:
        upstream, revision = value.rsplit("-", 1)
    return epoch, upstream, revision


def compare_versions(left, right):
    """Compare opkg/apk style versions (epoch, upstream, revision)."""
    left_epoch, left_upstream, left_revision = _split_version(left)
    right_epoch, right_upstream, right_revision = _split_version(right)
    if left_epoch != right_epoch:
        return -1 if left_epoch < right_epoch else 1
    result = _compare_version_part(left_upstream, right_upstream)
    if result:
        return -1 if result < 0 else 1
    result = _compare_version_part(left_revision, right_revision)
    if result:
        return -1 if result < 0 else 1
    return 0



def parse_status(text):
    rows=[]; current={}
    for line in text.replace("\r\n","\n").split("\n"):
        if not line.strip():
            if current:
                rows.append(current)
                current={}
            continue
        if line[:1] in (" ","\t") or ":" not in line:
            continue
        key,value=line.split(":",1)
        current[key.strip()]=value.strip()
    if current:
        rows.append(current)
    return rows


def status_text(rows):
    out=[]
    for row in rows:
        for key in ("Package","Version","Depends","Status","Architecture","Installed-Time","Auto-Installed","Description"):
            if row.get(key):
                out.append(f"{key}: {row[key]}")
        out.append("")
    return "\n".join(out)+"\n"


def read_status(workspace):
    path=Path(workspace)/"rootfs"/"usr"/"lib"/"opkg"/"status"
    return path, (path.read_text(encoding="utf-8",errors="replace") if path.is_file() else "")


def sanitize_windows_links(workspace,report):
    root=Path(workspace)/"rootfs"
    converted=0
    for path in root.rglob("*"):
        try:
            info=path.lstat()
        except OSError:
            continue
        if not getattr(info,"st_file_attributes",0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            continue
        if not path.is_symlink():
            continue
        rel=path.relative_to(root).as_posix()
        try:
            target=os.readlink(path)
            path.unlink()
            _write_placeholder(root,rel,"symlink",target,0o777,0,0,int(time.time()))
            _add_manifest(workspace,rel,{"orig":rel,"type":"symlink","target":target,
                                          "mode":0o777,"uid":0,"gid":0,"mtime":int(time.time())})
            converted+=1
        except OSError:
            continue
    if converted:
        report(f"已把 {converted} 个 Windows 符号链接转换为 Linux 链接占位")


def rebuild(image_root, workspace, report):
    from rootfs_workspace import rebuild_workspace,digest_root,MANIFEST
    sanitize_windows_links(workspace,report)
    import tempfile
    workspace=Path(workspace)
    with tempfile.TemporaryDirectory(prefix="pkg-rebuild-",dir=str(workspace.parent)) as folder:
        result=rebuild_workspace(image_root,workspace,Path(folder),report)
    manifest=workspace/MANIFEST
    if manifest.is_file():
        details=json.loads(manifest.read_text(encoding="utf-8"))
        details["rootfs_sha256"]=digest_root(result)
        manifest.write_text(json.dumps(details,ensure_ascii=False,separators=(",",":")),
                            encoding="utf-8")
    return result


def ar_members(data):
    # OpenWrt 的 .ipk 有 ar 容器，也有 tar.gz 容器（成员仍是
    # debian-binary/control.tar.gz/data.tar.gz）。
    try:
        with tarfile.open(fileobj=io.BytesIO(data),mode="r:*") as outer:
            members={}
            for member in outer.getmembers():
                if member.isfile():
                    name=member.name.lstrip("./")
                    members[name]=outer.extractfile(member).read()
            if "data.tar.gz" in members or "data.tar.xz" in members:
                return members
    except (tarfile.TarError, OSError):
        pass
    if not data.startswith(b"!<arch>\n"):
        raise ValueError("不是标准 .ipk（ar 或 tar.gz）文件")
    pos=8; result={}
    while pos+60<=len(data):
        header=data[pos:pos+60]; pos+=60
        name=header[:16].decode("ascii","replace").strip().rstrip("/")
        try:
            size=int(header[48:58].decode("ascii").strip())
        except ValueError:
            break
        payload=data[pos:pos+size]
        result[name]=payload
        pos+=size+(size&1)
    return result


def _add_manifest(workspace,rel,meta):
    manifest=Path(workspace)/MANIFEST
    details={}
    if manifest.is_file():
        try:
            details=json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError,ValueError):
            details={}
    details.setdefault("entries",{})[rel]=meta
    manifest.write_text(json.dumps(details,ensure_ascii=False,separators=(",",":")),
                        encoding="utf-8")


def _write_placeholder(root,rel,kind,target=None,mode=0o777,uid=0,gid=0,mtime=0,
                       major=None,minor=None):
    path=Path(root)/rel
    path.parent.mkdir(parents=True,exist_ok=True)
    lines=[PLACEHOLDER,"# 安装包中的 Linux 特殊条目。",f"type={kind}"]
    if kind=="symlink":
        lines.append(f"target={target}")
    elif kind in ("chardev","blockdev"):
        lines += [f"major={major}",f"minor={minor}"]
    lines += [f"mode={mode}",f"uid={uid}",f"gid={gid}",f"mtime={mtime}"]
    path.write_text("\n".join(lines)+"\n",encoding="utf-8")


def _extract_tar(payload,root,workspace):
    with tarfile.open(fileobj=io.BytesIO(payload),mode="r:*") as tar:
        members=tar.getmembers()
        names=[]; safe=[]; specials=[]; links=[]
        for member in members:
            name=member.name.lstrip("./")
            if not name or name.startswith("/") or ".." in Path(name).parts:
                continue
            if not member.isdir():
                names.append(name)
            if member.issym():
                specials.append(("symlink",name,member.linkname,member.mode,
                                 member.uid,member.gid,int(member.mtime),None,None))
                continue
            if member.ischr() or member.isblk():
                kind="chardev" if member.ischr() else "blockdev"
                specials.append((kind,name,None,member.mode,member.uid,member.gid,
                                 int(member.mtime),member.devmajor,member.devminor))
                continue
            if member.isfifo():
                specials.append(("fifo",name,None,member.mode,member.uid,member.gid,
                                 int(member.mtime),None,None))
                continue
            if member.islnk():
                links.append((name,member.linkname))
                continue
            Path(root,name).parent.mkdir(parents=True,exist_ok=True)
            safe.append(member)
        try:
            tar.extractall(path=root,members=safe,filter="tar")
        except TypeError:
            tar.extractall(path=root,members=safe)
    for name,target in links:
        src=Path(root)/target.lstrip("./"); dst=Path(root)/name
        if src.exists():
            dst.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(src,dst)
    for kind,name,target,mode,uid,gid,mtime,major,minor in specials:
        _write_placeholder(root,name,kind,target,mode,uid,gid,mtime,major,minor)
        rel=name.replace("\\","/")
        meta={"orig":rel,"type":kind,"mode":mode,"uid":uid,"gid":gid,"mtime":mtime}
        if kind=="symlink":
            meta["target"]=target
        elif kind in ("chardev","blockdev"):
            meta["major"]=major; meta["minor"]=minor
        _add_manifest(workspace,rel,meta)
    return names


def _enable_services(root, workspace, report, only=None):
    """模拟 OpenWrt 的 /etc/init.d/<svc> enable：创建 rc.d 启动链接。"""
    init=Path(root)/"etc"/"init.d"
    rcdir=Path(root)/"etc"/"rc.d"
    if not init.is_dir():
        return []
    rcdir.mkdir(parents=True,exist_ok=True)
    manifest=Path(workspace)/MANIFEST
    details={}
    if manifest.is_file():
        try:
            details=json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            details={}
    entries=details.setdefault("entries",{})
    enabled=[]
    for script in init.iterdir():
        if only is not None and script.name not in only:
            continue
        if not script.is_file():
            continue
        try:
            text=script.read_text(encoding="utf-8",errors="replace")
        except OSError:
            continue
        match=re.search(r"^\s*START\s*=\s*(\d+)",text,re.M)
        start=int(match.group(1)) if match else 99
        name=script.name
        rel=f"etc/rc.d/S{start:02d}{name}"
        target=rcdir/f"S{start:02d}{name}"
        if target.exists():
            continue
        target.write_text(
            PLACEHOLDER+"\n"
            "# 自动启用开机启动（由安装包管理器创建）。\n"
            "type=symlink\n"
            f"target=../init.d/{name}\n"
            "mode=511\nuid=0\ngid=0\n"
            f"mtime={int(time.time())}\n",encoding="utf-8")
        entries[rel]={"orig":rel,"type":"symlink","target":f"../init.d/{name}",
                      "mode":0o777,"uid":0,"gid":0,"mtime":int(time.time())}
        enabled.append(name)
    if enabled:
        manifest.write_text(json.dumps(details,ensure_ascii=False,separators=(",",":")),
                            encoding="utf-8")
        report("已启用开机启动："+"、".join(enabled))
    return enabled


def install_ipk(workspace, ipk, report):
    workspace=Path(workspace); root=workspace/"rootfs"
    data=Path(ipk).read_bytes()
    members=ar_members(data)
    data_name=next((n for n in members if n.startswith("data.tar")),None)
    control_name=next((n for n in members if n.startswith("control.tar")),None)
    if not data_name or not control_name:
        raise ValueError("缺少 data.tar 或 control.tar")
    control_members={}
    with tarfile.open(fileobj=io.BytesIO(members[control_name]),mode="r:*") as tar:
        for member in tar.getmembers():
            if member.isfile() and member.name.lstrip("./")=="control":
                control_members["control"]=tar.extractfile(member).read().decode("utf-8","replace")
                break
    control=parse_status(control_members.get("control",""))
    if not control:
        raise ValueError("control 文件无法解析")
    row=control[0]; name=row.get("Package"); version=row.get("Version","")
    if not name:
        raise ValueError("control 缺少 Package")
    status_path,text=read_status(workspace)
    existing=next((item for item in parse_status(text) if item.get("Package")==name),None)
    if existing is not None:
        current=existing.get("Version","")
        relation=compare_versions(version,current)
        if relation<=0:
            state="相同" if relation==0 else "更新"
            report(f"已安装{state}版本 {current}，跳过 {name} {version}")
            return name
        report(f"升级软件包 {name}：{current} → {version}")
        uninstall(workspace,[name],report)
        status_path,text=read_status(workspace)
    report(f"安装软件包 {name}…")
    installed={r.get("Package") for r in parse_status(text)}
    depends=[d.strip().split("(")[0].strip() for d in row.get("Depends","").split(",") if d.strip()]
    missing=[d for d in depends if d and d not in installed]
    if missing:
        report("注意：依赖未安装："+"、".join(missing))
    files=_extract_tar(members[data_name],root,workspace)
    init_names={Path(name).name for name in files if name.startswith("etc/init.d/")}
    _enable_services(root,workspace,report,init_names)
    rows=[r for r in parse_status(text) if r.get("Package")!=name]
    row.setdefault("Status","install user installed")
    rows.append(row); rows.sort(key=lambda r:r.get("Package",""))
    status_path.parent.mkdir(parents=True,exist_ok=True)
    status_path.write_text(status_text(rows),encoding="utf-8")
    info=root/"usr"/"lib"/"opkg"/"info"
    info.mkdir(parents=True,exist_ok=True)
    (info/f"{name}.list").write_text("".join(f"/{n}\n" for n in files if n),encoding="utf-8")
    (info/f"{name}.control").write_text(control_members["control"],encoding="utf-8")
    return name


def missing_dependencies(workspace,names):
    _,text=read_status(workspace)
    rows=parse_status(text)
    installed=set()
    for row in rows:
        installed.add(row.get("Package",""))
        for provide in row.get("Provides","").split(","):
            provide=provide.split("(")[0].strip()
            if provide:
                installed.add(provide)
    missing=[]
    for row in rows:
        if row.get("Package") not in names:
            continue
        for dep in row.get("Depends","").split(","):
            dep=dep.split("|")[0].split("(")[0].strip()
            if not dep or dep.startswith("@") or dep in installed:
                continue
            if dep not in missing:
                missing.append(dep)
    return missing


def _default_luci_config(root,app,config_name):
    for base in (app,config_name):
        folder=root/"usr/share"/base
        for name in ("0_default_config","default_config","config"):
            candidate=folder/name
            if candidate.is_file():
                try:
                    text=candidate.read_text(encoding="utf-8",errors="replace")
                except OSError:
                    continue
                if text.startswith(PLACEHOLDER):
                    continue
                return candidate
    return None


def _luci_app_controllers(root,only_packages=None):
    allowed=set()
    info=Path(root)/"usr/lib/opkg/info"
    if not info.is_dir():
        return allowed
    prefix="/usr/lib/lua/luci/controller/"
    for listing in info.glob("luci-app-*.list"):
        if only_packages is not None and listing.stem not in only_packages:
            continue
        try:
            text=listing.read_text(encoding="utf-8",errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            line=line.strip()
            if line.startswith(prefix) and line.endswith(".lua"):
                allowed.add(Path(line[len(prefix):]).stem)
    return allowed


def _needs_luci_repair(text):
    return bool(re.search(r'if\s+not\s+[\w.]*fs\.access\(\s*["\']/etc/config/',text))


def ensure_luci_configs(root,report,only_packages=None,require_guard=True):
    root=Path(root)
    allowed=_luci_app_controllers(root,only_packages)
    controllers=root/"usr/lib/lua/luci/controller"
    created=[]
    if not controllers.is_dir():
        return created
    for script in sorted(controllers.rglob("*.lua")):
        if script.stem not in allowed:
            continue
        try:
            text=script.read_text(encoding="utf-8",errors="replace")
        except OSError:
            continue
        if require_guard and not _needs_luci_repair(text):
            continue
        refs=[]
        for name in re.findall(r'/etc/config/([A-Za-z0-9_.-]+)',text):
            if name not in refs:
                refs.append(name)
        if not refs:
            continue
        app=script.stem.lower()
        selected=[name for name in refs if name.lower()==app]
        if not selected:
            selected=[name for name in refs if name.lower().startswith(app) or app.startswith(name.lower())]
        if not selected and len(refs)==1:
            selected=refs
        for config_name in selected:
            config=root/"etc/config"/config_name
            if config.exists():
                continue
            config.parent.mkdir(parents=True,exist_ok=True)
            default=_default_luci_config(root,script.stem,config_name)
            if default is not None:
                shutil.copy2(default,config)
            else:
                config.write_text("",encoding="utf-8")
            created.append(config_name)
            report(f"已创建 LuCI 菜单配置：/etc/config/{config_name}")
    return created


def ensure_luci_menus(root,report,only_packages=None,require_guard=True):
    root=Path(root)
    allowed=_luci_app_controllers(root,only_packages)
    controllers=root/"usr/lib/lua/luci/controller"
    menu_dir=root/"usr/share/luci/menu.d"
    if not controllers.is_dir():
        return []
    menu_dir.mkdir(parents=True,exist_ok=True)
    existing={}
    for item in menu_dir.glob("*.json"):
        try:
            existing[item.name]=item.read_text(encoding="utf-8",errors="replace")
        except OSError:
            pass
    combined="\n".join(existing.values())
    created=[]
    for script in sorted(controllers.rglob("*.lua")):
        if script.stem not in allowed:
            continue
        try:
            text=script.read_text(encoding="utf-8",errors="replace")
        except OSError:
            continue
        if require_guard and not _needs_luci_repair(text):
            continue
        app=script.stem
        parent_match=re.search(r'entry\(\{([^}]*)\}',text)
        parent=None
        if parent_match:
            parts=re.findall(r'["\']([^"\']+)["\']',parent_match.group(1))
            if parts and parts[0]=="admin" and len(parts)>=2:
                parent="/".join(parts[:2]+[app])
        if not parent:
            parent=f"admin/services/{app}"
        menu_path=parent
        key=f'"{menu_path}"'
        if key in combined:
            continue
        old=menu_dir/f"luci-app-{app}.json"
        if old.exists():
            oldtext=existing.get(old.name,"")
            if f'"path": "{parent}/settings"' in oldtext or f'"path": "{parent}-menu"' in oldtext:
                old.unlink()
        titles=re.findall(r'_\(\s*"([^"]+)"\s*\)',text)
        title=titles[0] if titles else app.replace("-"," ").title()
        orders=re.findall(r'entry\([^\n]*?,\s*(-?\d+)\s*\)',text)
        order=int(orders[0]) if orders else 90
        target=parent+"/settings" if '"settings"' in text else parent
        view_rel=app+"/launcher"
        action={"type":"view","path":view_rel}
        view_dir=root/"www/luci-static/resources/view"/app
        view_dir.mkdir(parents=True,exist_ok=True)
        view_file=view_dir/"launcher.js"
        if not view_file.is_file():
            parts=",".join(repr(part) for part in target.split("/"))
            view_file.write_text(
                "'use strict';\n'require view';\n\n"
                "return view.extend({\n"
                "\trender: function() {\n"
                f"\t\tvar url = L.url({parts});\n"
                "\t\treturn E('iframe', { src: url,\n"
                "\t\t\tstyle: 'width:100%;height:calc(100vh - 220px);min-height:520px;border:0;background:#fff' });\n"
                "\t},\n"
                "\thandleSaveApply: null,\n\thandleSave: null,\n\thandleReset: null\n"
                "});\n",encoding="utf-8")
        data={menu_path:{"title":title,"order":order,"action":action}}
        filename=menu_dir/f"luci-app-{app}-ubi.json"
        filename.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf-8")
        created.append(filename.name)
        report(f"已创建 LuCI 菜单入口：{menu_path}")
    return created


def ipk_fields(path):
    data=Path(path).read_bytes()
    members=ar_members(data)
    control_name=next((n for n in members if n.startswith("control.tar")),None)
    if not control_name:
        raise ValueError("缺少 control.tar")
    text=""
    with tarfile.open(fileobj=io.BytesIO(members[control_name]),mode="r:*") as tar:
        for member in tar.getmembers():
            if member.isfile() and member.name.lstrip("./")=="control":
                text=tar.extractfile(member).read().decode("utf-8","replace")
                break
    rows=parse_status(text)
    return rows[0] if rows else {}


def dedupe_packages(paths):
    """Keep one .ipk per package name, preferring the newest version."""
    unique={}
    for path in paths:
        try:
            fields=ipk_fields(path)
        except Exception:
            unique.setdefault(str(path),("",Path(path)))
            continue
        name=fields.get("Package") or Path(path).name
        version=fields.get("Version","")
        current=unique.get(name)
        if current is None or compare_versions(version,current[0])>0:
            unique[name]=(version,Path(path))
    return [item[1] for item in unique.values()]


def arch_compatible(package_arch, target_arch, package=""):
    """Whether user-space package architecture runs on the target firmware.

    OpenWrt baselines such as ``aarch64_generic`` are usable on the more
    specific ``aarch64_cortex-a53`` (and similar) targets, and a generic
    variant can be used on a target whose name extends it.  Kernel modules are
    tied to the exact target/kernel, so they must match exactly.
    """
    package_arch=(package_arch or "").strip()
    target_arch=(target_arch or "").strip()
    if not package_arch or package_arch in ("all","noarch") or not target_arch:
        return True
    if package_arch==target_arch:
        return True
    if (package or "").lower().startswith("kmod-"):
        return False
    if package_arch=="aarch64_generic" and target_arch.startswith("aarch64_"):
        return True
    if target_arch.startswith(package_arch+"_"):
        return True
    return False


def validate_ipk(path,target_arch,target_kernel,report):
    fields=ipk_fields(path)
    name=fields.get("Package",Path(path).name)
    arch=(fields.get("Architecture","") or "").strip()
    if not arch_compatible(arch,target_arch,name):
        raise ValueError(f"{name} 架构为 {arch}，当前固件为 {target_arch}，不能安装。")
    depends=fields.get("Depends","") or ""
    match=re.search(r'kernel\s*\(\s*=\s*([^)]+)\)',depends)
    if match and target_kernel:
        required=match.group(1).strip()
        if "~" in required:
            compatible=target_kernel==required
        else:
            compatible=target_kernel==required or target_kernel.startswith(required+"~")
        if not compatible:
            raise ValueError(f"{name} 要求内核 {required}，当前固件内核为 {target_kernel}，不能安装。")
    report(f"兼容性检查通过：{name} ({arch or '未声明架构'})")
    return fields


def uninstall(workspace, names, report):
    workspace=Path(workspace); root=workspace/"rootfs"
    status_path,text=read_status(workspace)
    rows=parse_status(text)
    removed=0
    for name in names:
        report(f"卸载软件包 {name}…")
        info=root/"usr"/"lib"/"opkg"/"info"
        list_file=info/f"{name}.list"
        if list_file.is_file():
            for line in list_file.read_text(encoding="utf-8",errors="replace").splitlines():
                rel=line.strip().lstrip("/")
                if not rel or ".." in Path(rel).parts:
                    continue
                target=root/rel
                try:
                    if target.is_symlink() or target.is_file():
                        target.unlink()
                    elif target.is_dir():
                        shutil.rmtree(target,ignore_errors=True)
                except OSError:
                    pass
            for path in info.glob(f"{name}.*"):
                try: path.unlink()
                except OSError: pass
        before=len(rows)
        rows=[r for r in rows if r.get("Package")!=name]
        if len(rows)!=before:
            removed+=1
    status_path.write_text(status_text(rows),encoding="utf-8")
    return removed


# ---------------------------------------------------------------- apk (25.12+)

def _apk_digest(data):
    return "Q1"+base64.b64encode(hashlib.sha256(data).digest()[:20]).decode()


def _apk_blocks(text):
    return [block for block in text.split("\n\n") if block.strip()]


def _apk_field(block, key):
    for line in block.splitlines():
        if line.startswith(key+":"):
            return line[len(key)+1:]
    return ""


def _apk_block_files(block):
    files=[]; current=""
    for line in block.splitlines():
        if line.startswith("F:"):
            current=line[2:].strip("/")
        elif line.startswith("R:"):
            name=line[2:]
            rel=(current+"/"+name).strip("/") if current else name
            files.append(rel)
    return files


def _apk_dev_numbers(data):
    value=int.from_bytes(data[:8],"little",signed=False)
    major=((value>>8)&0xfff)|((value>>32)&~0xfff)
    minor=(value&0xff)|((value>>12)&~0xff)
    return major,minor


def _write_apk_entry(workspace, root, entry):
    rel=entry["path"]; kind=entry["kind"]; mode=entry.get("mode",0o644)
    target=root/rel
    if kind=="dir":
        target.mkdir(parents=True,exist_ok=True)
        return
    target.parent.mkdir(parents=True,exist_ok=True)
    if kind=="file":
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target,ignore_errors=True)
        elif target.is_symlink():
            target.unlink()
        target.write_bytes(entry.get("data") or b"")
        try: os.chmod(target, mode & 0o7777)
        except OSError: pass
        try: os.utime(target,(entry.get("mtime",0),entry.get("mtime",0)))
        except OSError: pass
        return
    if kind=="symlink":
        try:
            if target.is_dir() and not target.is_symlink():
                shutil.rmtree(target,ignore_errors=True)
            elif target.exists() or target.is_symlink():
                target.unlink()
        except OSError:
            pass
        _write_placeholder(root,rel,"symlink",entry.get("target") or "",mode,0,0,entry.get("mtime",0))
        _add_manifest(workspace,rel,{"orig":rel,"type":"symlink",
                                     "target":entry.get("target") or "","mode":mode,
                                     "uid":0,"gid":0,"mtime":entry.get("mtime",0)})
        return
    major=minor=None
    if kind in ("chardev","blockdev") and entry.get("data"):
        major,minor=_apk_dev_numbers(entry["data"])
    _write_placeholder(root,rel,kind,None,mode,0,0,entry.get("mtime",0),major,minor)
    meta={"orig":rel,"type":kind,"mode":mode,"uid":0,"gid":0,"mtime":entry.get("mtime",0)}
    if kind in ("chardev","blockdev"):
        meta.update(major=major,minor=minor)
    _add_manifest(workspace,rel,meta)


def install_apk(workspace, apk, report, arch=""):
    """Install an APK v3 package into an apk-based rootfs (experimental)."""
    import apk_v3
    workspace=Path(workspace); root=workspace/"rootfs"
    db_path=root/"lib/apk/db/installed"
    if not db_path.is_file():
        raise ValueError("此固件不是 apk 包管理（缺少 /lib/apk/db/installed）")
    meta,entries=apk_v3.read_package(apk)
    name=meta.get("name") or Path(apk).stem
    version=meta.get("version","")
    package_arch=meta.get("arch","")
    if not arch_compatible(package_arch,arch,name):
        raise ValueError(f"{name} 架构为 {package_arch}，当前固件为 {arch}，不能安装。")
    report(f"安装 apk 软件包 {name} {version}…")
    text=db_path.read_text(encoding="utf-8",errors="replace")
    blocks=_apk_blocks(text)
    existing=next((block for block in blocks if _apk_field(block,"P")==name),None)
    if existing is not None:
        current=_apk_field(existing,"V")
        relation=compare_versions(version,current)
        if relation<=0:
            state="相同" if relation==0 else "更新"
            report(f"已安装{state}版本 {current}，跳过 {name} {version}")
            return name
        report(f"升级 apk 软件包 {name}：{current} → {version}")
        for rel in _apk_block_files(existing):
            path=root/rel
            try:
                if path.is_symlink() or path.is_file():
                    path.unlink()
            except OSError:
                pass
        blocks=[block for block in blocks if block is not existing]
        db_path.write_text("\n\n".join(blocks)+("\n\n" if blocks else ""),
                           encoding="utf-8",newline="\n")
    for entry in entries:
        _write_apk_entry(workspace,root,entry)
    init_names={os.path.basename(entry["path"]) for entry in entries
                if entry["path"].startswith("etc/init.d/")}
    _enable_services(root,workspace,report,init_names)
    package_bytes=Path(apk).read_bytes()
    checksum=meta.get("checksum") or _apk_digest(package_bytes)
    lines=["C:"+checksum,"P:"+name]
    if version: lines.append("V:"+version)
    if package_arch: lines.append("A:"+package_arch)
    lines.append(f"S:{len(package_bytes)}")
    if meta.get("installed_size"): lines.append(f"I:{meta['installed_size']}")
    if meta.get("description"):
        lines.append("T:"+" ".join(str(meta["description"]).split()))
    if meta.get("url"): lines.append("U:"+str(meta["url"]))
    if meta.get("license"): lines.append("L:"+str(meta["license"]))
    if meta.get("origin"): lines.append("o:"+str(meta["origin"]))
    if meta.get("maintainer"): lines.append("m:"+str(meta["maintainer"]))
    lines.append("k:100")
    if meta.get("depends"): lines.append("D:"+" ".join(meta["depends"]))
    if meta.get("provides"): lines.append("p:"+" ".join(meta["provides"]))
    lines.append("f:S")
    current=None
    for entry in entries:
        rel=entry["path"]
        if entry["kind"]=="dir":
            lines.append("F:"+rel)
            current=rel
            continue
        directory=os.path.dirname(rel)
        if directory!=current:
            lines.append("F:"+directory)
            current=directory
        lines.append("R:"+os.path.basename(rel))
        lines.append(f"a:0:0:{entry.get('mode',0o644)&0o7777:o}")
        if entry["kind"]=="symlink":
            lines.append("Z:"+_apk_digest((entry.get("target") or "").encode()))
        else:
            lines.append("Z:"+_apk_digest(entry.get("data") or b""))
    text=db_path.read_text(encoding="utf-8",errors="replace").rstrip("\n")
    if text: text+="\n\n"
    db_path.write_text(text+"\n".join(lines)+"\n",encoding="utf-8",newline="\n")
    world=root/"etc/apk/world"
    if world.is_file():
        lines=world.read_text(encoding="utf-8",errors="replace").splitlines()
        if name not in lines:
            lines.append(name)
            world.write_text("\n".join(lines)+"\n",encoding="utf-8",newline="\n")
    return name
