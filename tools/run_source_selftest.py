import os
import subprocess
import sys
from pathlib import Path

root = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
build = root / "_ubi62_build"
report = root / "_source_selftest_report.txt"
out = root / "_source_selftest.bin"
for path in (report, out):
    path.unlink(missing_ok=True)
env = os.environ.copy()
env["PYTHONPATH"] = str(build) + os.pathsep + str(build / "vendor") + os.pathsep + str(build / "shims")
cmd = [sys.executable, "app.py", "--self-test-gui",
       r"C:\Users\Administrator\Desktop\op逆向\cudy_tr3000-256mb-v1-dts-sysupgrade.bin",
       str(out), "drop", str(report)]
print("cmd", cmd)
try:
    result = subprocess.run(cmd, cwd=build, env=env, capture_output=True, timeout=90)
    print("exit", result.returncode)
    print("stdout", result.stdout.decode("utf-8", "replace")[-3000:])
    print("stderr", result.stderr.decode("utf-8", "replace")[-3000:])
except subprocess.TimeoutExpired as error:
    print("TIMEOUT")
    print("stdout", (error.stdout or b"").decode("utf-8", "replace")[-3000:])
    print("stderr", (error.stderr or b"").decode("utf-8", "replace")[-3000:])
print("report exists", report.exists())
if report.exists():
    print(report.read_text(errors="replace")[:500])
