import gzip
import urllib.request

urls = [
    "https://downloads.openwrt.org/releases/21.02.7/packages/aarch64_cortex-a53/packages/Packages.gz",
    "https://downloads.openwrt.org/releases/22.03.7/packages/aarch64_cortex-a53/packages/Packages.gz",
    "https://downloads.openwrt.org/releases/23.05.5/packages/aarch64_cortex-a53/packages/Packages.gz",
]
for url in urls:
    try:
        data = urllib.request.urlopen(url, timeout=30).read()
        text = gzip.decompress(data).decode("utf-8", "replace")
        index = text.find("Package: dropbear\n")
        print(url, len(text), index)
        if index >= 0:
            print(text[index:index + 800])
    except Exception as error:
        print("fail", url, error)
