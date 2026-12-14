import gzip
import urllib.request

urls = [
    "https://downloads.openwrt.org/releases/21.02.7/targets/mediatek/mt7981/packages/Packages.gz",
    "https://downloads.openwrt.org/releases/21.02.7/targets/mediatek/filogic/packages/Packages.gz",
    "https://downloads.openwrt.org/releases/22.03.7/targets/mediatek/filogic/packages/Packages.gz",
    "https://downloads.openwrt.org/releases/21.02.7/packages/aarch64_cortex-a53/base/Packages.gz",
]
for url in urls:
    try:
        text = gzip.decompress(urllib.request.urlopen(url, timeout=30).read()).decode("utf-8", "replace")
        idx = text.find("Package: dropbear")
        print(url, len(text), idx)
        if idx >= 0:
            print(text[idx:idx + 500])
    except Exception as error:
        print("fail", url, error)
