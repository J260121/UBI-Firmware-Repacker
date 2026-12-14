import ctypes
import subprocess
import time
from ctypes import wintypes
from pathlib import Path

root = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
exe = root / "c" / "OpenWrt-Flash-Splitter-GUI.exe"
flags = 0x00000008 | 0x00000200
proc = subprocess.Popen([str(exe)], creationflags=flags, close_fds=True,
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL)
time.sleep(2.0)
user32 = ctypes.windll.user32
main = []


@ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
def find_main(hwnd, lparam):
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value == proc.pid and user32.IsWindowVisible(hwnd):
        n = user32.GetWindowTextLengthW(hwnd)
        b = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, b, n + 1)
        if "Flash Splitter" in b.value:
            main.append(hwnd)
    return True


user32.EnumWindows(find_main, 0)
print("main", main)
if main:
    m = main[0]
    r = wintypes.RECT(); user32.GetWindowRect(m, ctypes.byref(r))
    c = wintypes.RECT(); user32.GetClientRect(m, ctypes.byref(c))
    print("rect", r.left, r.top, r.right, r.bottom, "client", c.right, c.bottom)

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def child(hwnd, lparam):
        rr = wintypes.RECT(); user32.GetWindowRect(hwnd, ctypes.byref(rr))
        n = user32.GetWindowTextLengthW(hwnd)
        b = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, b, n + 1)
        cls = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, cls, 64)
        print(hex(hwnd), cls.value, repr(b.value), "visible", user32.IsWindowVisible(hwnd),
              "rect", rr.left - r.left, rr.top - r.top, rr.right - rr.left, rr.bottom - rr.top)
        return True

    user32.EnumChildWindows(m, child, 0)
proc.terminate()
