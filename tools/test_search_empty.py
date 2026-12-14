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
state = {"done": False}


def tick():
    if state["done"]:
        return
    if app.running or app.mirror is None or not app.available_packages:
        root.after(500, tick)
        return
    state["done"] = True
    try:
        app.package_search.set("no-such-plugin-zzzz")
        app.package_filter.set("可安装")
        app.refresh_packages()
        print("rows", len(app.package_list.get_children()))
        print("loaded", app.package_list_loaded)
        print("search", app.package_search_entry.state())
        print("filter", app.package_filter_box.state())
        app.running = True
        app.sync_controls()
        print("during", app.package_search_entry.state())
        app.running = False
        app.sync_controls()
        print("after", app.package_search_entry.state())
    except Exception as error:
        print("ERR", error)
    root.destroy()


root.after(500, tick)
root.after(60000, lambda: (print("TIMEOUT", app.status.get()), root.destroy()))
root.mainloop()
