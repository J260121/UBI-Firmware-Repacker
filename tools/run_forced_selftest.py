import os
import subprocess
import sys
from pathlib import Path

root = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
build = root / "_ubi62_build"
report = root / "_forced_report.txt"
out = root / "_forced_out.bin"
for path in (report, out):
    path.unlink(missing_ok=True)
env = os.environ.copy()
env["PYTHONPATH"] = str(build) + os.pathsep + str(build / "vendor") + os.pathsep + str(build / "shims")
source = r"C:\Users\Administrator\Desktop\op逆向\ikuai_q6000-emmc-sysupgrade-993aa807c7e547a1a0ccc257dc7b081f.bin"
cmd = [sys.executable, "app.py", "--self-test-gui", source, str(out), "drop", str(report)]
print(cmd)
result = subprocess.run(cmd, cwd=build, env=env, capture_output=True, timeout=300)
print("exit", result.returncode)
print("stderr", result.stderr.decode("utf-8", "replace")[-1000:])
print("report", report.read_text(errors="replace")[:400] if report.exists() else "missing")
