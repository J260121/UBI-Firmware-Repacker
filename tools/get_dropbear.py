import io
import tarfile
import urllib.request
from pathlib import Path

root = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
url = "https://downloads.openwrt.org/releases/23.05.5/targets/mediatek/filogic/packages/dropbear_2022.82-6_aarch64_cortex-a53.ipk"
ipk = urllib.request.urlopen(url, timeout=60).read()
print("ipk", len(ipk), ipk[:8])
outer = tarfile.open(fileobj=io.BytesIO(ipk), mode="r:gz")
members = {m.name: m for m in outer.getmembers()}
print("outer", list(members))
data_member = members.get("data.tar.gz") or members.get("./data.tar.gz")
control_member = members.get("control.tar.gz") or members.get("./control.tar.gz")
data = outer.extractfile(data_member).read()
if control_member:
    control_tar = outer.extractfile(control_member).read()
    with tarfile.open(fileobj=io.BytesIO(control_tar), mode="r:gz") as ct:
        for m in ct.getmembers():
            print("control", m.name, m.size)
with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
    for member in tar.getmembers():
        print(member.name, member.size, member.type, member.linkname)
    out = root / "_dropbear_pkg"
    out.mkdir(exist_ok=True)
    tar.extractall(out)
print("extracted to", out)
