import gzip
import urllib.request

for rel in ("22.03.7", "23.05.5", "24.10.0"):
    for feed in ("base", "packages"):
        url = f"https://downloads.openwrt.org/releases/{rel}/packages/aarch64_cortex-a53/{feed}/Packages.gz"
        try:
            text = gzip.decompress(urllib.request.urlopen(url, timeout=30).read()).decode("utf-8", "replace")
            idx = text.find("Package: dropbear")
            print(rel, feed, len(text), idx)
            if idx >= 0:
                print(text[idx:idx + 600])
        except Exception as error:
            print("fail", rel, feed, error)
