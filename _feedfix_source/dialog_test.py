import tkinter as tk
from types import SimpleNamespace
from app import Application
root=tk.Tk()
root.withdraw()
app=Application(root)
app.image=SimpleNamespace(release={'DISTRIB_ARCH':'aarch64_cortex-a53'})
app.show_package_download(('',[('luci-app-ssr-plus_198-r5_all.ipk','https://example/a.ipk'),
                               ('mihomo_1.19.33-r1_aarch64_cortex-a53.ipk','https://example/b.ipk')]))
root.mainloop()
