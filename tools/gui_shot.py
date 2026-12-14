import ctypes
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    ctypes.windll.user32.SetProcessDPIAware()
import subprocess
import time
from ctypes import wintypes
from pathlib import Path

from PIL import ImageGrab

root = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
exe = root / "c" / "OpenWrt-Flash-Splitter-GUI.exe"
flags = 0x00000008 | 0x00000200
proc = subprocess.Popen([str(exe)], creationflags=flags, close_fds=True,
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL)
time.sleep(2.0)
user32 = ctypes.windll.user32


@ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
def enum_proc(hwnd, lparam):
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value != proc.pid or not user32.IsWindowVisible(hwnd):
        return True
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    if "Flash Splitter" in buf.value:
        r = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        c = wintypes.RECT()
        user32.GetClientRect(hwnd, ctypes.byref(c))
        try:
            dpi = ctypes.windll.user32.GetDpiForWindow(hwnd)
        except Exception:
            dpi = 0
        try:
            aware = ctypes.c_int()
            ctypes.windll.shcore.GetProcessDpiAwareness(proc.pid, ctypes.byref(aware))
        except Exception:
            aware = None
        print("window", r.left, r.top, r.right, r.bottom,
              "client", c.right, c.bottom, "dpi", dpi,
              "awareness", getattr(aware, "value", aware),
              "screen", user32.GetSystemMetrics(0), user32.GetSystemMetrics(1))
        ImageGrab.grab().save(root / "gui-full.png")
    return True


user32.EnumWindows(enum_proc, 0)
proc.terminate()
