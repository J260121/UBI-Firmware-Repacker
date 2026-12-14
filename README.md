# UBI Firmware Repacker (sfsk)

Windows GUI tool for unpacking and rebuilding OpenWrt / ImmortalWrt / MediaTek Filogic firmware.

## Features

- UBI, FIT/FDT, DTS and SquashFS inspection/editing
- sysupgrade TAR, factory and raw UBI output
- DTS/FDT and DTS migration editor synchronization
- ImmortalWrt / OpenWrt package source auto-detection
- opkg `.ipk` and apk `.apk` package support
- Parallel package downloads with aggregate progress
- luci-app only filter in package list
- Automatic firmware naming from the applied DTS model
- Explicit UBI capacity handling and 80% capacity threshold
- Force SSH banner, LAN address and empty root password
- `固件明细.txt` output with MD5, size, model and installed luci-app packages

## Layout

- `_feedfix_source/` - Python source
- `tools/` - build and test helpers
- `sqfs-tools/`, `dts-tools/` - external helper binaries
- `repacker-source.zip` - packaged source snapshot

## Build

```bat
python tools/prepare_feedfix_build.py
python -m PyInstaller --noconfirm --clean --onefile --noconsole --noupx ^
  --runtime-tmpdir "." ^
  --add-data "repacker-source.zip;." ^
  --add-data "sqfs-tools;sqfs-tools" ^
  --add-data "dts-tools;dts-tools" ^
  --add-data "shims;." ^
  --paths . --paths vendor --paths shims ^
  --collect-submodules ubireader ^
  --collect-submodules PySquashfsImage ^
  --exclude-module cryptography ^
  --exclude-module lzallright ^
  --exclude-module lzo ^
  --exclude-module zstandard ^
  --exclude-module lz4 ^
  --name UBI-Firmware-Repacker-x64-full-ubi62-sfsk-feedfix app.py
```

Generated firmware BIN files, working directories, caches and build output are intentionally excluded.

## License

MIT
