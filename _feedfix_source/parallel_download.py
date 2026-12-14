"""Parallel HTTP downloads with aggregate speed/progress reporting."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import threading
import time

import cancel
from netutil import open_url


def _size_text(value):
    value = float(value or 0)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024 or unit == "GiB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{value:.1f} GiB"


def download_files(items, temp, report, workers=6, phase="下载"):
    """Download ``items`` concurrently.

    Each item is ``{"url": ..., "name": ..., "timeout": ..., "size": ...}``.
    Returns local paths in the same order as ``items``.
    """
    temp = Path(temp)
    temp.mkdir(parents=True, exist_ok=True)
    stage = f"{phase}:{time.monotonic_ns()}"
    entries = []
    for item in items:
        if isinstance(item, (tuple, list)):
            item = {"url": item[0], "name": item[1]}
        item = dict(item)
        if not item.get("url"):
            continue
        item["name"] = Path(item.get("name") or item["url"].rsplit("/", 1)[-1]).name
        item["target"] = temp / item["name"]
        entries.append(item)
    if not entries:
        return []
    lock = threading.Lock()
    total = {entry["name"]: int(entry.get("size") or 0) for entry in entries}
    done = 0
    files_done = 0
    started = time.monotonic()
    last_emit = [0.0]
    progress = getattr(report, "progress", None)

    def emit(current="", force=False):
        if progress is None:
            return
        now = time.monotonic()
        with lock:
            if not force and now - last_emit[0] < 0.2:
                return
            last_emit[0] = now
            bytes_done = done
            bytes_total = sum(total.values())
        elapsed = max(0.1, now - started)
        progress(stage, phase, bytes_done, bytes_total, bytes_done / elapsed,
                 files_done, len(entries), current)

    def fetch(entry):
        nonlocal done, files_done
        target = entry["target"]
        if target.is_file() and target.stat().st_size > 0:
            with lock:
                size = target.stat().st_size
                total[entry["name"]] = max(total[entry["name"]], size)
                done += size
                files_done += 1
            report(f"使用本地缓存 {target.name}")
            emit(target.name)
            return target
        partial = target.with_suffix(target.suffix + ".part")
        emit(entry["name"], force=True)
        try:
            with open_url(entry["url"], timeout=entry.get("timeout") or 120,
                          attempts=entry.get("attempts") or 3) as response:
                length = int(response.headers.get("Content-Length") or 0)
                if length:
                    with lock:
                        total[entry["name"]] = max(total[entry["name"]], length)
                with partial.open("wb") as out:
                    while True:
                        cancel.check()
                        chunk = response.read(256 * 1024)
                        if not chunk:
                            break
                        out.write(chunk)
                        with lock:
                            done += len(chunk)
                        emit(entry["name"])
            partial.replace(target)
            with lock:
                files_done += 1
            report(f"完成 {target.name}")
            emit(target.name, force=True)
            return target
        except Exception:
            try:
                partial.unlink()
            except OSError:
                pass
            raise

    paths = [None] * len(entries)
    with ThreadPoolExecutor(max_workers=max(1, min(int(workers or 6), len(entries)))) as pool:
        futures = {pool.submit(fetch, entry): index for index, entry in enumerate(entries)}
        for future in as_completed(futures):
            index = futures[future]
            paths[index] = future.result()
    return paths
