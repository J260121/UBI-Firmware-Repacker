import ctypes
import subprocess
import time
from ctypes import wintypes
from pathlib import Path
from PIL import ImageGrab

root = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
exe = root / "_ubi62_build" / "dist" / "UBI-Firmware-Repacker-x64-full-ubi62-wifi.exe"
proc = subprocess.Popen([str(exe)], cwd=str(root), creationflags=0x00000008,
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL)
time.sleep(4)
user32 = ctypes.windll.user32
found = []

@ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
def enum(hwnd, lp):
    if not user32.IsWindowVisible(hwnd):
        return True
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    if buf.value:
        print("window", hwnd, repr(buf.value))
    if buf.value == "UBI Destroyed Test":
        found.append(hwnd)
    return True

user32.EnumWindows(enum, 0)
print("found", found)
if found:
    hwnd = found[0]
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.5)
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    ImageGrab.grab(bbox=(rect.left, rect.top, rect.right, rect.bottom)).save(root / "ubi-destroyed-title.png")
    print("saved", rect.left, rect.top, rect.right, rect.bottom)
proc.terminate()
