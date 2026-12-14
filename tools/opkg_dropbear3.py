import gzip
import urllib.request

for url in [
    "https://downloads.openwrt.org/releases/21.02.7/packages/aarch64_cortex-a53/base/Packages.gz",
    "https://downloads.openwrt.org/releases/21.02.7/packages/aarch64_cortex-a53/packages/Packages.gz",
    "https://downloads.openwrt.org/releases/21.02.7/targets/mediatek/mt7981/packages/Packages.gz",
]:
    try:
        text = gzip.decompress(urllib.request.urlopen(url, timeout=30).read()).decode("utf-8", "replace")
        print(url, "dropbear", text.find("dropbear"), "Package: dropbear", text.find("Package: dropbear"))
        i = text.find("dropbear")
        if i >= 0:
            print(text[max(0, i - 200):i + 500])
    except Exception as error:
        print("fail", url, error)
