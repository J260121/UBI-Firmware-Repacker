import ctypes
import json
import subprocess
import time
from ctypes import wintypes
from pathlib import Path

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    ctypes.windll.user32.SetProcessDPIAware()

root = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
exe = root / "c" / "OpenWrt-Flash-Splitter-GUI.exe"
out = root / "_gui_test_out"
image = r"D:\Temp\QQ\277221866\FileRecv\tr3000-128m-x1pro编程器.BIN"
if out.exists():
    import shutil
    shutil.rmtree(out, ignore_errors=True)

proc = subprocess.Popen([str(exe)], creationflags=0x00000008 | 0x00000200,
                        close_fds=True, stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(2)
user32 = ctypes.windll.user32
main = []


@ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
def find(hwnd, lp):
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value == proc.pid and user32.IsWindowVisible(hwnd):
        n = user32.GetWindowTextLengthW(hwnd)
        b = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, b, n + 1)
        if "Flash Splitter" in b.value:
            main.append(hwnd)
    return True


user32.EnumWindows(find, 0)
print("main", main)
if main:
    h = main[0]
    user32.SetWindowTextW(user32.GetDlgItem(h, 1001), image)
    user32.SetWindowTextW(user32.GetDlgItem(h, 1003), str(out))
    user32.SendMessageW(user32.GetDlgItem(h, 1008), 0x00F5, 0, 0)  # BM_CLICK
    deadline = time.time() + 45
    while time.time() < deadline:
        time.sleep(2)
        manifest = out / "manifest.json"
        if manifest.is_file():
            print("manifest found")
            break
    log = user32.GetDlgItem(h, 1012)
    n = user32.GetWindowTextLengthW(log)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(log, buf, n + 1)
    print("log len", n)
    print(buf.value[-800:])
    if (out / "manifest.json").is_file():
        d = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        print("partitions", len(d["partitions"]), "volumes", len(d["volumes"]))
        print([p["file"] for p in d["partitions"]])
proc.terminate()
