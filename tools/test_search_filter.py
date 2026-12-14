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
    if app.running or not app.mirror or not app.available_packages:
        root.after(500, tick)
        return
    state["done"] = True
    try:
        app.package_search.set("zerotier")
        root.update_idletasks()
        rows = app.package_list.get_children()
        print("search rows", len(rows))
        print([app.package_list.item(row, "values") for row in rows[:5]])
        app.package_filter.set("已安装")
        app.package_search.set("")
        app.refresh_packages()
        rows = app.package_list.get_children()
        print("installed rows", len(rows), len(app.installed_packages))
        print(all(app.package_list.item(row, "values")[2] == "已安装" for row in rows))
        app.package_filter.set("可安装")
        app.refresh_packages()
        print("available rows", len(app.package_list.get_children()))
        print("selectmode", app.package_list.cget("selectmode"))
        print("buttons", [button.cget("text") for button in app.package_buttons])
    except Exception as error:
        print("ERR", error)
    root.destroy()


root.after(500, tick)
root.after(60000, lambda: (print("TIMEOUT", app.status.get()), root.destroy()))
root.mainloop()
