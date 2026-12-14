import gzip
import urllib.request

for rel in ("21.02.7", "22.03.7", "23.05.5", "24.10.0"):
    for target in ("mediatek/filogic", "mediatek/mt7981"):
        url = f"https://downloads.openwrt.org/releases/{rel}/targets/{target}/packages/Packages.gz"
        try:
            text = gzip.decompress(urllib.request.urlopen(url, timeout=30).read()).decode("utf-8", "replace")
            idx = text.find("Package: dropbear")
            print(rel, target, len(text), idx)
            if idx >= 0:
                print(text[idx:idx + 500])
        except Exception as error:
            print("fail", rel, target, error)
