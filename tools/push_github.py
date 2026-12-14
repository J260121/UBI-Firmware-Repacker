"""Create the GitHub repository and upload the repacker source."""
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

OWNER = "J260121"
REPO = "UBI-Firmware-Repacker"
ROOT = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
TOKEN = os.environ.get("GH_TOKEN", "").strip()
if not TOKEN:
    raise SystemExit("GH_TOKEN is not set")
API = "https://api.github.com"


def request(method, path, payload=None, expected=(200, 201, 204)):
    url = API + path
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "token " + TOKEN)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("User-Agent", "sfsk-sync")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=120) as response:
            body = response.read()
            return response.status, json.loads(body.decode("utf-8")) if body else None
    except urllib.error.HTTPError as error:
        body = error.read().decode("utf-8", "replace")
        if error.code not in expected:
            raise RuntimeError(f"{method} {path}: {error.code} {body[:1000]}") from error
        return error.code, None


status, user = request("GET", "/user")
print("token user:", user.get("login"), "status", status)
if user.get("login") != OWNER:
    raise SystemExit("token belongs to a different GitHub user")

status, repo = request("GET", f"/repos/{OWNER}/{REPO}", expected=(200, 404))
if status == 404:
    status, repo = request("POST", "/user/repos", {
        "name": REPO,
        "description": "UBI Firmware Repacker (sfsk) - UBI/FIT/SquashFS firmware repacker GUI",
        "private": False,
        "auto_init": False,
        "has_issues": True,
        "has_wiki": False,
    })
    print("created", repo.get("html_url"))
else:
    print("exists", repo.get("html_url"))

# Keep the repository's existing tree if it already has content.
base_tree = None
try:
    ref_status, ref = request("GET", f"/repos/{OWNER}/{REPO}/git/ref/heads/main", expected=(200, 404))
    if ref_status == 200:
        parent_sha = ref["object"]["sha"]
        _, commit = request("GET", f"/repos/{OWNER}/{REPO}/git/commits/{parent_sha}")
        base_tree = commit["tree"]["sha"]
        parents = [parent_sha]
    else:
        parents = []
except Exception:
    parents = []

files = {}


def add(path, repo_path, mode="100644"):
    if path.is_file():
        files[repo_path] = (path, mode)


def add_tree(directory, prefix, exclude_names=(), exclude_suffixes=()):
    for path in sorted(directory.rglob("*")):
        if not path.is_file():
            continue
        if any(part in exclude_names for part in path.parts):
            continue
        if path.suffix.lower() in exclude_suffixes:
            continue
        rel = path.relative_to(directory).as_posix()
        add(path, f"{prefix}/{rel}", "100755" if path.suffix.lower() in (".sh",) else "100644")


add_tree(ROOT / "_feedfix_source", "_feedfix_source",
         exclude_names={"__pycache__", "工作目录", "安装包缓存", "dist", "build"},
         exclude_suffixes={".pyc", ".log", ".bin"})
add_tree(ROOT / "tools", "tools", exclude_names={"__pycache__"}, exclude_suffixes={".pyc", ".log"})
for name in ("sqfs-tools", "dts-tools"):
    add_tree(ROOT / "_feedfix_build" / name, name, exclude_names={"__pycache__"})
add(ROOT / "_feedfix_build" / "repacker-source.zip", "repacker-source.zip")
add(ROOT / "LICENSE", "LICENSE")

files[".gitignore"] = (None, """__pycache__/
*.pyc
工作目录/
安装包缓存/
dist/
build/
*.log
*.bin
""")
files["README.md"] = (None, """# UBI Firmware Repacker (sfsk)

Windows GUI tool for unpacking and rebuilding OpenWrt / ImmortalWrt / MediaTek Filogic firmware.

## Features

- UBI, FIT/FDT, DTS and SquashFS inspection/editing
- sysupgrade TAR, factory and raw UBI output
- DTS/FDT and DTS migration editor synchronization
- ImmortalWrt / OpenWrt package source auto-detection
- opkg `.ipk` and apk `.apk` package support
- Parallel package downloads with aggregate progress
- luci-app only filter in package list
- Automatic firmware naming from the applied DTS model
- Explicit UBI capacity handling and 80% capacity threshold
- Force SSH banner, LAN address and empty root password
- `固件明细.txt` output with MD5, size, model and installed luci-app packages

## Layout

- `_feedfix_source/` - Python source
- `tools/` - build and test helpers
- `sqfs-tools/`, `dts-tools/` - external helper binaries
- `repacker-source.zip` - packaged source snapshot

## Build

```bat
python tools/prepare_feedfix_build.py
python -m PyInstaller --noconfirm --clean --onefile --noconsole --noupx ^
  --runtime-tmpdir "." ^
  --add-data "repacker-source.zip;." ^
  --add-data "sqfs-tools;sqfs-tools" ^
  --add-data "dts-tools;dts-tools" ^
  --add-data "shims;." ^
  --paths . --paths vendor --paths shims ^
  --collect-submodules ubireader ^
  --collect-submodules PySquashfsImage ^
  --exclude-module cryptography ^
  --exclude-module lzallright ^
  --exclude-module lzo ^
  --exclude-module zstandard ^
  --exclude-module lz4 ^
  --name UBI-Firmware-Repacker-x64-full-ubi62-sfsk-feedfix app.py
```

Generated firmware BIN files, working directories, caches and build output are intentionally excluded.

## License

MIT
""".replace("\\n", "\n"))
files["requirements.txt"] = (None, "PyInstaller>=6.0\n")

# Upload files as blobs.
blobs = []
for index, (repo_path, (path, mode)) in enumerate(sorted(files.items()), 1):
    if path is None:
        content = mode.encode("utf-8")
        mode = "100644"
    else:
        content = path.read_bytes()
    _, blob = request("POST", f"/repos/{OWNER}/{REPO}/git/blobs", {
        "content": base64.b64encode(content).decode("ascii"),
        "encoding": "base64",
    })
    blobs.append({"path": repo_path, "mode": mode, "type": "blob", "sha": blob["sha"]})
    if index % 25 == 0:
        print("uploaded", index, "/", len(files))

tree_payload = {"tree": blobs}
if base_tree:
    tree_payload["base_tree"] = base_tree
_, tree = request("POST", f"/repos/{OWNER}/{REPO}/git/trees", tree_payload)
_, commit = request("POST", f"/repos/{OWNER}/{REPO}/git/commits", {
    "message": "Initial import of UBI-Firmware-Repacker (sfsk)",
    "tree": tree["sha"],
    "parents": parents,
})
if parents:
    request("PATCH", f"/repos/{OWNER}/{REPO}/git/refs/heads/main", {"sha": commit["sha"], "force": True})
else:
    request("POST", f"/repos/{OWNER}/{REPO}/git/refs", {
        "ref": "refs/heads/main",
        "sha": commit["sha"],
    })
try:
    request("PATCH", f"/repos/{OWNER}/{REPO}", {"default_branch": "main"})
except Exception:
    pass
print("commit", commit["sha"])
print("files", len(blobs))
print("repo https://github.com/%s/%s" % (OWNER, REPO))
