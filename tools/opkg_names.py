import gzip
import urllib.request

url = "https://downloads.openwrt.org/releases/21.02.7/packages/aarch64_cortex-a53/base/Packages.gz"
text = gzip.decompress(urllib.request.urlopen(url, timeout=30).read()).decode("utf-8", "replace")
for line in text.splitlines():
    if line.startswith("Package:") and ("drop" in line.lower() or "ssh" in line.lower() or "telnet" in line.lower()):
        print(line)
print("total packages", text.count("Package:"))
