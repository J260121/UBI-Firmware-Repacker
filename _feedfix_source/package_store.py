"""Local package bundles: one folder per package name, containing the .ipk and deps.

Layout::

    <cache>/<package-name>/
        manifest.json
        <package-name>_<version>_<arch>.ipk
        <dependency>_<version>_<arch>.ipk

The manifest records SHA-256 for every file, the package/version/architecture
from each control file, and the source URL.  A bundle is only used when every
recorded file still hashes to the manifest and the main package control still
matches the folder; otherwise the caller refreshes it from the link.
"""
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from datetime import datetime, timezone

FORMAT = 1
MANIFEST = "manifest.json"
ONLINE_INDEX = "online-index.json"
NAME_OK = re.compile(r"[A-Za-z0-9][A-Za-z0-9+_.-]{0,127}")


def safe_name(name):
    value = re.sub(r"[^A-Za-z0-9+_.-]+", "_", (name or "").strip())
    value = value.strip("._-")
    return value[:120] or "package"


def package_from_filename(filename):
    stem = Path(filename).name
    if stem.lower().endswith(".ipk"):
        stem = stem[:-4]
    # OpenWrt filenames are <package>_<version>_<architecture>.ipk.  Package
    # names may contain underscores, versions start with a digit.
    match = re.match(r"^(.+?)_([0-9][^_]*)_([^_]+)$", stem)
    return match.group(1) if match else stem


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _fields(path):
    from package_manager import ipk_fields
    try:
        return ipk_fields(path) or {}
    except Exception:
        return {}


def _read_manifest(folder):
    path = Path(folder) / MANIFEST
    if not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) and value.get("format") == FORMAT else None


def _write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)


@dataclass
class Bundle:
    folder: Path
    files: list = field(default_factory=list)
    manifest: dict = field(default_factory=dict)

    @property
    def package(self):
        return self.manifest.get("package", self.folder.name)

    @property
    def main(self):
        main = self.manifest.get("main", "")
        if main:
            path = self.folder / main
            if path.is_file():
                return path
        for path in self.files:
            if _fields(path).get("Package") == self.package:
                return path
        return self.files[-1] if self.files else None

    def install_order(self):
        """Dependencies first, main package last."""
        main = self.main
        if not main:
            return []
        return [path for path in self.files if path != main] + [main]

    @property
    def source(self):
        return self.manifest.get("source", "")


def verify(folder, target_arch="", target_kernel="", report=None, require_manifest=True):
    """Return a Bundle when the folder is intact, otherwise None.

    Hashing is mandatory for a cached bundle: a folder that has files but no
    manifest is considered stale and will be refreshed from its URL.
    """
    folder = Path(folder)
    manifest = _read_manifest(folder)
    if manifest is None:
        if report and require_manifest:
            report(f"本地安装包目录缺少校验清单：{folder}")
        return None
    entries = manifest.get("files")
    if not isinstance(entries, list) or not entries:
        return None
    files = []
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("name"):
            return None
        path = folder / entry["name"]
        if not path.is_file():
            if report:
                report(f"本地安装包缺少文件：{entry['name']}")
            return None
        if sha256(path) != entry.get("sha256"):
            if report:
                report(f"本地安装包校验失败（SHA-256）：{entry['name']}")
            return None
        fields = _fields(path)
        if not fields.get("Package"):
            if report:
                report(f"本地安装包内容无效：{entry['name']}")
            return None
        if entry.get("package") and fields.get("Package") != entry["package"]:
            if report:
                report(f"本地安装包名称与清单不符：{entry['name']}")
            return None
        files.append(path)
    package = manifest.get("package") or folder.name
    main_name = manifest.get("main", "")
    main = folder / main_name if main_name else None
    if main is None or not main.is_file():
        candidates = [path for path in files if _fields(path).get("Package") == package]
        main = candidates[0] if candidates else None
    if main is None:
        if report:
            report(f"本地安装包目录没有主包：{folder.name}")
        return None
    if target_arch:
        arch = (_fields(main).get("Architecture") or "").strip()
        if arch and arch != "all" and arch != target_arch:
            if report:
                report(f"本地安装包架构不符：{arch}，目标 {target_arch}")
            return None
    if target_kernel:
        from package_manager import validate_ipk
        try:
            validate_ipk(main, target_arch, target_kernel, report or (lambda _msg: None))
        except Exception as error:
            if report:
                report(f"本地安装包兼容性校验失败：{error}")
            return None
    return Bundle(folder, files, manifest)


def find_local(root, remote_name="", package_name="", target_arch="", target_kernel="", report=None):
    """Find a verified local bundle matching a remote filename or package name."""
    root = Path(root)
    if not root.is_dir():
        return None
    wanted = package_name or package_from_filename(remote_name)
    candidates = []
    folder = root / safe_name(wanted)
    if folder.is_dir():
        candidates.append(folder)
    for item in root.iterdir():
        if not item.is_dir() or item in candidates:
            continue
        manifest = _read_manifest(item) or {}
        if manifest.get("package") == wanted:
            candidates.append(item)
            continue
        if remote_name and (item / remote_name).is_file():
            candidates.append(item)
    for folder in candidates:
        bundle = verify(folder, target_arch, target_kernel, report)
        if not bundle:
            continue
        if bundle.package == wanted:
            return bundle
        # GitHub filenames may carry a release prefix (for example
        # ``23.05-..._luci-app-xxx.ipk``); an exact file match is sufficient.
        if remote_name and (bundle.folder / remote_name).is_file():
            return bundle
    return None


def local_links(root):
    """Return ``(filename, '')`` entries for every verified local bundle."""
    root = Path(root)
    if not root.is_dir():
        return []
    links = []
    for folder in sorted(root.iterdir()):
        if not folder.is_dir():
            continue
        bundle = verify(folder, report=lambda _msg: None)
        if bundle and bundle.main:
            links.append((bundle.main.name, ""))
    return links


def save_bundle(root, package, source_url, main, dependencies=(), report=None, arch="", version=""):
    """Copy main+dependencies into one package folder and atomically write the manifest."""
    root = Path(root)
    folder = root / safe_name(package)
    folder.mkdir(parents=True, exist_ok=True)
    paths = [Path(main), *[Path(item) for item in dependencies]]
    names = []
    for path in paths:
        if not path.is_file():
            continue
        target = folder / path.name
        if path.resolve() != target.resolve():
            shutil.copy2(path, target)
        if target.name not in names:
            names.append(target.name)
    # Remove stale .ipk files from an older revision of this same bundle.
    for old in folder.glob("*.ipk"):
        if old.name not in names:
            try:
                old.unlink()
            except OSError:
                pass
    main_target = folder / Path(main).name
    entries = []
    for path in [folder / name for name in names]:
        fields = _fields(path)
        entries.append({
            "name": path.name,
            "sha256": sha256(path),
            "package": fields.get("Package", ""),
            "version": fields.get("Version", ""),
            "arch": fields.get("Architecture", ""),
            "main": path.name == main_target.name,
        })
    manifest = {
        "format": FORMAT,
        "package": package,
        "version": version or _fields(main_target).get("Version", ""),
        "arch": arch or _fields(main_target).get("Architecture", ""),
        "source": source_url,
        "updated": datetime.now(timezone.utc).isoformat(),
        "main": main_target.name,
        "files": entries,
    }
    _write_json(folder / MANIFEST, manifest)
    if report:
        report(f"本地安装包已保存：{folder}（{len(entries)} 个文件，SHA-256 校验通过）")
    return verify(folder, arch, "", report, require_manifest=True)


def add_files(bundle, paths, report=None):
    """Add dependency files to an existing bundle and rewrite its manifest."""
    folder = Path(bundle.folder)
    existing = {path.name for path in bundle.files}
    for path in paths:
        path = Path(path)
        target = folder / path.name
        if path.resolve() != target.resolve():
            shutil.copy2(path, target)
        existing.add(target.name)
    return save_bundle(folder.parent, bundle.package, bundle.source,
                       bundle.main, [folder / name for name in existing if name != bundle.main.name],
                       report, bundle.manifest.get("arch", ""), bundle.manifest.get("version", ""))


def _online_path(root):
    return Path(root) / ONLINE_INDEX


def _dedupe(values):
    result = []
    for value in values:
        if value and value not in result:
            result.append(value)
    return result


def _as_list(value):
    if isinstance(value, list):
        return [item for item in value if item]
    if isinstance(value, str) and value:
        return [value]
    return []


def _package_entries(item):
    """Return an ordered ``{name: (version, arch)}`` map from a record.

    Handles current aligned arrays, older de-duplicated arrays (shorter than
    the package list) and the original scalar fields.
    """
    names = _as_list(item.get("package"))
    versions = _as_list(item.get("version"))
    arches = _as_list(item.get("arch"))
    if len(versions) != len(names):
        if len(versions) == 1:
            versions = versions * len(names)
        else:
            versions = (versions + [""] * len(names))[:len(names)]
    if len(arches) != len(names):
        if len(arches) == 1:
            arches = arches * len(names)
        else:
            arches = (arches + [""] * len(names))[:len(names)]
    entries = {}
    for name, version, arch in zip(names, versions, arches):
        if name and name not in entries:
            entries[name] = (version, arch)
    return entries


def load_online(root):
    """Return remembered online installs: one record per source URL.

    ``package`` / ``version`` / ``arch`` are aligned arrays (same index), and
    ``download`` is a de-duplicated array.  Older files are migrated in place.
    """
    path = _online_path(root)
    if not path.is_file():
        return []
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(value, dict):
        value = value.get("packages", [])
    records = []
    index = {}
    changed = False

    def record_for(source, entries):
        key = source or tuple(entries)
        record = index.get(key)
        if record is None:
            record = {"_entries": {}, "download": []}
            index[key] = record
            records.append(record)
        for name, pair in entries.items():
            record["_entries"].setdefault(name, pair)
        return record

    for item in value:
        if not isinstance(item, dict):
            continue
        entries = _package_entries(item)
        if not entries:
            continue
        source = item.get("source", "")
        existed = (source or tuple(entries)) in index
        record = record_for(source, entries)
        if existed:
            changed = True
        links = _dedupe(_as_list(item.get("download")) or _as_list(item.get("downloads")))
        record["download"] = _dedupe(record["download"] + links)
        record.setdefault("source", source)
        if "installed_at" in item:
            record["installed_at"] = item["installed_at"]
        if "last_used_at" in item and "last_used_at" not in record:
            record["last_used_at"] = item["last_used_at"]
        for field in ("folder", "main", "files"):
            if field in item and field not in record:
                record[field] = item[field]
        if not isinstance(item.get("package"), list) or not isinstance(item.get("version"), list) \
                or not isinstance(item.get("arch"), list) or not isinstance(item.get("download"), list):
            changed = True

    for record in records:
        entries = record.pop("_entries")
        names = list(entries)
        record["package"] = names
        record["version"] = [entries[name][0] for name in names]
        record["arch"] = [entries[name][1] for name in names]
        if "downloads" in record:
            record.pop("downloads", None)
            changed = True
    if changed:
        save_online(root, records)
    return records


def record_online(root, source_url, packages, downloads=None):
    """Remember a successful online install, one record per source URL.

    ``packages`` is an iterable of ``(name, version, arch)``.  Arrays stay
    aligned by index and all data is de-duplicated.
    """
    if not source_url:
        return None
    entries = {}
    for name, version, arch in packages:
        if name:
            entries[name] = (version or "", arch or "")
    if not entries:
        return None
    records = load_online(root)
    existing = next((item for item in records if item.get("source") == source_url), None)
    links = _dedupe(list(downloads or []))
    if existing is not None:
        for name, version, arch in zip(existing.get("package", []),
                                       existing.get("version", []),
                                       existing.get("arch", [])):
            entries.setdefault(name, (version, arch))
        links = _dedupe(links + existing.get("download", []))
        records = [item for item in records if item.get("source") != source_url]
    names = list(entries)
    now = datetime.now(timezone.utc).isoformat()
    record = {
        "package": names,
        "version": [entries[name][0] for name in names],
        "arch": [entries[name][1] for name in names],
        "source": source_url,
        "download": links or [source_url],
        "installed_at": now,
        "last_used_at": now,
    }
    if existing is not None and existing.get("installed_at"):
        record["installed_at"] = existing["installed_at"]
    records.insert(0, record)
    save_online(root, records)
    return record


def touch_online(root, source_url, when=None):
    """Mark a remembered source as used, keeping the first install time."""
    if not source_url:
        return None
    records = load_online(root)
    stamp = (when or datetime.now(timezone.utc)).isoformat()
    changed = False
    for item in records:
        if item.get("source") == source_url:
            item["last_used_at"] = stamp
            changed = True
    if changed:
        save_online(root, records)
    return stamp if changed else None


def save_online(root, records):
    path = _online_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = []
    for item in records:
        canonical = {}
        for key in ("package", "version", "arch", "source", "download",
                    "installed_at", "last_used_at"):
            if key in item:
                canonical[key] = item[key]
        for key, value in item.items():
            if key not in canonical:
                canonical[key] = value
        ordered.append(canonical)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps({"format": FORMAT, "packages": ordered},
                                    ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def remember_online(root, bundle, source_url, download_url=""):
    """Record a successfully installed online bundle for later direct use."""
    if not source_url:
        return None
    record = {
        "package": [bundle.package],
        "version": _dedupe([bundle.manifest.get("version", "")]),
        "arch": _dedupe([bundle.manifest.get("arch", "")]),
        "source": source_url,
        "download": [download_url or source_url],
        "folder": bundle.folder.name,
        "main": bundle.main.name if bundle.main else "",
        "files": [path.name for path in bundle.files],
        "installed_at": datetime.now(timezone.utc).isoformat(),
    }
    records = [item for item in load_online(root) if item.get("source") != source_url]
    records.insert(0, record)
    save_online(root, records)
    return record


def forget_online(root, package, source=""):
    records = []
    for item in load_online(root):
        packages = _as_list(item.get("package"))
        if package in packages and (not source or item.get("source") == source):
            packages = [name for name in packages if name != package]
            if not packages:
                continue
            item = dict(item)
            item["package"] = packages
        records.append(item)
    save_online(root, records)
