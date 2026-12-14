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


def report():
    try:
        print("running", app.running)
        print("mirror", app.mirror.base if app.mirror else None, app.mirror.format if app.mirror else None)
        print("available", len(app.available_packages))
        print("rows", len(app.package_list.get_children()))
        print("hint", app.package_hint.cget("text"))
        print("image_edited", app.image.edited if app.image else None)
    except Exception as error:
        print("ERR", error)
    root.destroy()


root.after(30000, report)
root.mainloop()
