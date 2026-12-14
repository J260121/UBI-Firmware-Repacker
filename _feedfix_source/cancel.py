"""协作式取消：让打包/解包任务能被“强制结束”。

外部工具（sqfs2tar / tar2sqfs / dtc）用 Popen 启动并登记；强制结束时先
kill 这些子进程，再让 Python 循环在下一个检查点抛出 Cancelled。
"""
from __future__ import annotations

import subprocess
import threading


class Cancelled(Exception):
    """用户强制结束了当前操作。"""


_event = threading.Event()
_procs = set()
_lock = threading.Lock()


def reset() -> None:
    _event.clear()


def request() -> None:
    _event.set()


def is_set() -> bool:
    return _event.is_set()


def check() -> None:
    if _event.is_set():
        raise Cancelled("操作已被强制结束")


def register(proc) -> None:
    with _lock:
        _procs.add(proc)


def unregister(proc) -> None:
    with _lock:
        _procs.discard(proc)


def kill_all() -> None:
    _event.set()
    with _lock:
        procs = list(_procs)
    for proc in procs:
        try:
            proc.kill()
        except Exception:
            pass


def run(command, **kwargs):
    """subprocess.run 的可取消版本，返回 (returncode, stdout, stderr)。"""
    check()
    proc = subprocess.Popen(command, **kwargs)
    register(proc)
    try:
        out, err = proc.communicate()
    finally:
        unregister(proc)
    check()
    return proc.returncode, out, err
