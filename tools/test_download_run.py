import sys
import tempfile
import tkinter as tk
from pathlib import Path

rootdir = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
sys.path.insert(0, str(rootdir / "_feedfix_build"))
sys.path.insert(0, str(rootdir / "_feedfix_build" / "vendor"))
sys.path.insert(0, str(rootdir / "_feedfix_build" / "shims"))
from app import Application
from parallel_download import download_files

root = tk.Tk()
root.withdraw()
app = Application(root)
temp = Path(tempfile.mkdtemp(prefix="dl-test-", dir=str(rootdir)))


def work(report):
    items = [
        {"url": "https://mirror.nju.edu.cn/immortalwrt/releases/packages-24.10/aarch64_cortex-a53/base/Packages.gz",
         "name": "a.gz"},
        {"url": "https://mirror.nju.edu.cn/immortalwrt/releases/packages-24.10/aarch64_cortex-a53/luci/Packages.gz",
         "name": "b.gz"},
    ]
    return download_files(items, temp, report, workers=2, phase="测试")


def done(paths):
    print("DONE", [p.name for p in paths])
    print("STATUS", app.status.get())
    root.destroy()


app.run("测试多线程下载…", work, done)
root.after(15000, lambda: (print("TIMEOUT", app.status.get()), root.destroy()))
root.mainloop()
