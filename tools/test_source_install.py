import sys
import tkinter as tk
from pathlib import Path

rootdir = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
sys.path.insert(0, str(rootdir / "_feedfix_build"))
sys.path.insert(0, str(rootdir / "_feedfix_build" / "vendor"))
sys.path.insert(0, str(rootdir / "_feedfix_build" / "shims"))
from app import Application

root = tk.Tk()
root.withdraw()
app = Application(root)
app.load(Path(r"C:\Users\Administrator\Desktop\op逆向\cudy_tr3000-256mb-v1-dts-sysupgrade.bin"))
state = {"started": False}


def tick():
    if app.running:
        root.after(500, tick)
        return
    if not state["started"]:
        if app.mirror is None or not app.available_packages:
            root.after(1000, tick)
            return
        name = "kmod-dummy"
        meta = app.available_packages.get(name)
        print("meta", bool(meta), "mirror", app.mirror.base if app.mirror else None)
        if not meta:
            root.destroy()
            return
        state["started"] = True
        app.packages_installed = lambda result: (
            print("RESULT", result[0], result[1], result[2]), root.destroy())
        app.install_from_source(name, meta)
        root.after(500, tick)
        return
    root.after(500, tick)


root.after(500, tick)
root.after(90000, lambda: (print("TIMEOUT", app.status.get()), root.destroy()))
root.mainloop()
