import ctypes
import subprocess
import time
from ctypes import wintypes
from pathlib import Path

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    ctypes.windll.user32.SetProcessDPIAware()
user32 = ctypes.windll.user32
root = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
exe = root / "c" / "OpenWrt-Flash-Splitter-GUI.exe"
proc = subprocess.Popen([str(exe)], creationflags=0x00000008 | 0x00000200,
                        close_fds=True, stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(2)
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
h = main[0]
for cid, name in ((1001, "input"), (1003, "output"), (1008, "start"), (1012, "log"), (1013, "status")):
    c = user32.GetDlgItem(h, cid)
    r = wintypes.RECT(); user32.GetWindowRect(c, ctypes.byref(r))
    print(name, hex(c), "enabled", user32.IsWindowEnabled(c), "rect", r.left, r.top, r.right, r.bottom)
inp = user32.GetDlgItem(h, 1001)
out = user32.GetDlgItem(h, 1003)
start = user32.GetDlgItem(h, 1008)
user32.SetWindowTextW(inp, r"D:\Temp\QQ\277221866\FileRecv\tr3000-128m-x1pro编程器.BIN")
user32.SetWindowTextW(out, str(root / "_gui_test_out2"))
time.sleep(0.5)
for cid, name in ((1001, "input"), (1003, "output")):
    c = user32.GetDlgItem(h, cid)
    n = user32.GetWindowTextLengthW(c)
    b = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(c, b, n + 1)
    print(name, "text", b.value, "uni", user32.IsWindowUnicode(c), "len_ext", user32.GetWindowTextLengthW(c), "sm", user32.SendMessageW(c, 0x000E, 0, 0))
print("click", user32.SendMessageW(start, 0x00F5, 0, 0))
print("post WM_COMMAND", user32.PostMessageW(h, 0x0111, (1008 | (0 << 16)), start))
time.sleep(3)
for cid, name in ((1012, "log"), (1013, "status")):
    c = user32.GetDlgItem(h, cid)
    n = user32.GetWindowTextLengthW(c)
    b = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(c, b, n + 1)
    print(name, n, b.value[:300])
print("proc poll", proc.poll())
proc.terminate()
