import re
import urllib.request

text = urllib.request.urlopen("https://infraroot.at/pub/squashfs/windows/", timeout=30).read().decode("utf-8", "replace")
links = [item for item in re.findall(r'href="([^"]+)"', text) if "mingw64" in item and item.endswith(".zip")]
print(links)
print(links[-1])
