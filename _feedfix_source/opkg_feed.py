"""Resolve and download OpenWrt opkg dependencies from firmware feeds."""
from dataclasses import dataclass
from pathlib import Path
import gzip
import io
import re
import urllib.parse
import urllib.request
from netutil import open_url


@dataclass
class FeedPackage:
    name: str
    version: str
    architecture: str
    filename: str
    depends: list
    provides: list
    feed: str

    @property
    def url(self):
        return urllib.parse.urljoin(self.feed.rstrip('/')+'/', self.filename)


#: 备用软件源主机。所有主机都保存与原站完全一致目录结构（releases/snapshots），
#: 因此同一个链接只替换主机名即可兼容任何一个固件版本。
MIRROR_HOSTS = {
    "immortalwrt": (
        "https://mirror.nju.edu.cn/immortalwrt",
        "https://mirrors.ustc.edu.cn/immortalwrt",
        "https://mirrors.sjtug.sjtu.edu.cn/immortalwrt",
        "https://mirrors.cernet.edu.cn/immortalwrt",
        "https://downloads.immortalwrt.org",
    ),
    "openwrt": (
        "https://mirrors.tuna.tsinghua.edu.cn/openwrt",
        "https://mirror.sjtu.edu.cn/openwrt",
        "https://mirror.nju.edu.cn/openwrt",
        "https://mirrors.aliyun.com/openwrt",
        "https://mirrors.bfsu.edu.cn/openwrt",
        "https://mirrors.cernet.edu.cn/openwrt",
        "https://downloads.openwrt.org",
    ),
}

FEED_NAMES = ("base", "luci", "packages", "routing", "telephony")
FAMILY_LABELS = {"immortalwrt": "ImmortalWrt", "openwrt": "OpenWrt"}
MAX_VERSIONS = 6
_LISTING_CACHE = {}


def feed_entries(text):
    """Return ``(feed_name, feed_url)`` pairs from distfeeds.conf text."""
    entries = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith('src/gz ') and not line.startswith('src '):
            continue
        parts = line.split()
        if len(parts) >= 3:
            entries.append((parts[1], parts[2]))
    return entries


def feed_urls(text):
    return [url for _name, url in feed_entries(text)]


def feed_family(url):
    """Guess which upstream a feed URL belongs to."""
    lower = (url or "").lower()
    if "immortalwrt" in lower:
        return "immortalwrt"
    if "openwrt" in lower:
        return "openwrt"
    if "/packages-" in lower:
        return "immortalwrt"
    return ""


def _package_suffix(url):
    path = urllib.parse.urlsplit(url).path
    for marker in ("/releases/", "/snapshots/"):
        index = path.find(marker)
        if index >= 0:
            return path[index:]
    return ""


def _release_key(version):
    numbers = [int(item) for item in re.findall(r"\d+", version or "")][:3]
    while len(numbers) < 3:
        numbers.append(0)
    return tuple(numbers)


def _release_series(version):
    match = re.match(r"(\d+)\.(\d+)", version or "")
    return f"{int(match.group(1))}.{int(match.group(2))}" if match else ""


def _listing(host):
    """Read the release directory of a mirror once, newest first."""
    if host in _LISTING_CACHE:
        return _LISTING_CACHE[host]
    versions = []
    try:
        with open_url(host.rstrip('/')+'/releases/', timeout=8, attempts=1) as response:
            page = response.read(262144).decode('utf-8', 'replace')
        versions = sorted({item for item in re.findall(r'href="(\d+\.\d+(?:\.\d+)*)/"', page)},
                          key=_release_key, reverse=True)
    except Exception:
        versions = []
    _LISTING_CACHE[host] = versions
    return versions


def _ordered_versions(release, versions):
    """Order release names: exact firmware release first, then the same series,
    then the nearest major versions.  Unknown lists fall back to the release."""
    release = (release or "").strip()
    if release == "SNAPSHOT":
        return ["SNAPSHOT"]
    if not versions:
        versions = [release] if release else []
    ordered = []
    if release:
        ordered.append(release)
    if release:
        same = [item for item in versions
                if item != release and _release_series(item) == _release_series(release)]
        same.sort(key=_release_key, reverse=True)
        ordered.extend(same)
        base = _release_key(release)
        others = [item for item in versions if item not in ordered]
        others.sort(key=lambda item: (abs(_release_key(item)[0] - base[0]),
                                      abs(_release_key(item)[1] - base[1]),
                                      -_release_key(item)[2]))
        ordered.extend(others)
    else:
        ordered.extend(versions)
    result = []
    for item in ordered:
        if item and item not in result:
            result.append(item)
    return result[:MAX_VERSIONS]


def _version_feeds(family, base, version, arch, target):
    base = base.rstrip('/')
    label = "immortalwrt" if family == "immortalwrt" else "openwrt"
    feeds = []
    for name in FEED_NAMES:
        if version == "SNAPSHOT":
            url = f"{base}/snapshots/packages/{arch}/{name}"
        else:
            url = f"{base}/releases/{version}/packages/{arch}/{name}"
        feeds.append((f"{label}_{name}", url))
    if target:
        if version == "SNAPSHOT":
            feeds.append((f"{label}_target", f"{base}/snapshots/targets/{target}/packages"))
        else:
            feeds.append((f"{label}_target", f"{base}/releases/{version}/targets/{target}/packages"))
    return feeds


def fallback_sources(arch, release="", target="", family="", entries=None,
                     include_mirrors=True):
    """Yield backup feed sources, in the order they should be tried.

    Each item is ``(label, feeds, persist, base, version)`` where ``feeds`` is a
    list of ``(name, url)`` pairs.  ``persist`` is true for the same-path
    mirrors so the working mirror can be written back into the firmware.
    """
    entries = list(entries or [])
    preferred = ""
    if entries:
        # 固件自带 distfeeds 指向哪个上游，就优先用哪个上游的备用源。
        preferred = feed_family(entries[0][1])
    if not preferred:
        preferred = {"immortalwrt": "immortalwrt", "fanchmwrt": "openwrt",
                     "openwrt": "openwrt", "lede": "openwrt"}.get((family or "").lower(), "")
    families = [preferred] if preferred else []
    for name in ("immortalwrt", "openwrt"):
        if name not in families:
            families.append(name)
    if include_mirrors:
        for name in families:
            for base in MIRROR_HOSTS[name]:
                mapped = []
                for feed_name, url in entries:
                    if feed_family(url) != name:
                        continue
                    suffix = _package_suffix(url)
                    if not suffix:
                        continue
                    mapped.append((feed_name, base.rstrip('/') + suffix))
                if not mapped:
                    continue
                yield (f"镜像源 {base}", mapped, True, base, "")
    if not arch:
        return
    for name in families:
        for base in MIRROR_HOSTS[name]:
            for version in _ordered_versions(release, _listing(base)):
                feeds = _version_feeds(name, base, version, arch, target)
                label = f"{FAMILY_LABELS[name]} {base} {version}"
                yield (label, feeds, False, base, version)


def probe_feed(feeds, timeout=8):
    """Quick check whether the base feed of a source is reachable."""
    if not feeds:
        return False
    try:
        _name, url = feeds[0]
    except (TypeError, ValueError):
        url = feeds[0]
    try:
        with open_url(url.rstrip('/')+'/Packages.gz', timeout=timeout, attempts=1) as response:
            response.read(4)
        return True
    except Exception:
        return False


def _parse_index(text,feed):
    packages=[]
    current={}
    for line in text.replace('\r\n','\n').split('\n'):
        if not line.strip():
            if current.get('Package'):
                packages.append(FeedPackage(
                    current['Package'],current.get('Version',''),
                    current.get('Architecture',''),current.get('Filename',''),
                    [d.strip() for d in current.get('Depends','').split(',') if d.strip()],
                    [p.strip() for p in current.get('Provides','').split(',') if p.strip()],
                    feed))
                current={}
            continue
        if line[:1] in (' ','\t') or ':' not in line:
            continue
        key,value=line.split(':',1)
        current[key.strip()]=value.strip()
    if current.get('Package'):
        packages.append(FeedPackage(
            current['Package'],current.get('Version',''),
            current.get('Architecture',''),current.get('Filename',''),
            [d.strip() for d in current.get('Depends','').split(',') if d.strip()],
            [p.strip() for p in current.get('Provides','').split(',') if p.strip()],
            feed))
    return packages


def load_index(feeds,arch,report,timeout=45,attempts=4):
    index={}
    for feed in feeds:
        page=None
        for name in ('Packages.gz','Packages'):
            url=feed.rstrip('/')+'/'+name
            try:
                with open_url(url,timeout=timeout,attempts=attempts) as response:
                    raw=response.read()
                if name.endswith('.gz'):
                    raw=gzip.decompress(raw)
                page=raw.decode('utf-8','replace')
                break
            except Exception:
                continue
        if page is None:
            continue
        for package in _parse_index(page,feed):
            if package.architecture not in ('', 'all', arch):
                continue
            index[package.name]=package
        report(f'已加载软件源：{feed}')
    return index


def _clean_dep(dep):
    dep=dep.split('|')[0].strip()
    if dep.startswith('@'):
        return ''
    return dep.split('(')[0].strip()


def resolve(index,installed,wanted):
    providers={}
    for package in index.values():
        for provide in package.provides:
            providers.setdefault(provide.split('(')[0].strip(),package)
    chosen={}
    missing=[]
    def need(name,stack):
        name=_clean_dep(name)
        if not name or name in installed or name in stack:
            return
        package=index.get(name) or providers.get(name)
        if package is None:
            if name not in missing:
                missing.append(name)
            return
        if package.name in chosen:
            return
        chosen[package.name]=package
        stack.add(name)
        for dep in package.depends:
            need(dep,stack)
        stack.discard(name)
    for name in wanted:
        need(name,set())
    return list(chosen.values()),missing


def download(packages,temp,report):
    from parallel_download import download_files
    items=[]
    for package in packages:
        items.append({'url': package.url, 'name': Path(package.filename).name,
                      'timeout': 120})
    if items:
        report(f'并行下载 {len(items)} 个依赖包…')
    return download_files(items,temp,report,workers=6,phase='依赖包')
