import sys
import tkinter as tk
from pathlib import Path

rootdir = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
sys.path.insert(0, str(rootdir / "_feedfix_build"))
sys.path.insert(0, str(rootdir / "_feedfix_build" / "vendor"))
sys.path.insert(0, str(rootdir / "_feedfix_build" / "shims"))
from app import Application
from device_settings import DeviceSettings

out = rootdir / "_nand256_out.bin"
out.unlink(missing_ok=True)
root = tk.Tk()
root.withdraw()
app = Application(root)
app.exported = lambda result, parent=None: (
    print("EXPORTED", result), print("STATUS", app.status.get()), root.destroy())
app.load(Path(r"C:\Users\Administrator\Desktop\op逆向\cudy_tr3000-256mb-v1-dts-sysupgrade.bin"))


def tick():
    if app.running:
        root.after(500, tick)
        return
    if app.image is None:
        root.after(500, tick)
        return
    app.device_settings = DeviceSettings(nand=256 * 1024**2)
    app.export_to(out)
    root.after(500, tick)


root.after(500, tick)
root.after(120000, lambda: (print("TIMEOUT", app.status.get()), root.destroy()))
root.mainloop()
print("files", list(rootdir.glob("_nand256_out*")))
