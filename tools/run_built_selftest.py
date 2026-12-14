import subprocess
from pathlib import Path

root = Path(r"C:\Users\Administrator\Documents\deepseek-harness\default-workspace\uboot-reverse")
exe = root / "_ubi62_build" / "dist" / "UBI-Firmware-Repacker-x64-full-ubi62-wifi.exe"
out = root / "_built_selftest.bin"
report = root / "_built_selftest_report.txt"
for path in (out, report):
    path.unlink(missing_ok=True)
cmd = [str(exe), "--self-test-gui",
       r"C:\Users\Administrator\Desktop\op逆向\cudy_tr3000-256mb-v1-dts-sysupgrade.bin",
       str(out), "drop", str(report)]
print("cmd", cmd)
try:
    result = subprocess.run(cmd, timeout=180, capture_output=True,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    print("exit", result.returncode)
    print("stderr", result.stderr.decode("utf-8", "replace")[-1000:])
except subprocess.TimeoutExpired:
    print("TIMEOUT")
print("report", report.exists())
if report.exists():
    print(report.read_text(errors="replace")[:500])
