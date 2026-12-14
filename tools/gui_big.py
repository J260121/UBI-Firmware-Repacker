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
proc = subprocess.Popen([str(exe)], creationflags=0x00000008 | 0x00000200,
                        close_fds=True, stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(1.5)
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
if main:
    h = main[0]
    user32.SetWindowPos(h, 0, 60, 60, 1400, 900, 0x0004 | 0x0010)
    time.sleep(1.5)
    r = wintypes.RECT()
    user32.GetWindowRect(h, ctypes.byref(r))
    print("rect", r.left, r.top, r.right, r.bottom)
    ImageGrab.grab(bbox=(r.left, r.top, r.right, r.bottom)).save(root / "gui-c-big.png")
proc.terminate()
