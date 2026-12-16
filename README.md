# QQ群 与 闲鱼
<img src="image  /qq-group.png">
# UBI Firmware Repacker (sfsk)

Windows GUI tool for unpacking and rebuilding OpenWrt / ImmortalWrt / MediaTek Filogic firmware.

## Features

- UBI, FIT/FDT, DTS and SquashFS inspection/editing
- sysupgrade TAR, factory and raw UBI output
- DTS/FDT and DTS migration editor synchronization
- ImmortalWrt / OpenWrt package source auto-detection
- opkg `.ipk` and experimental apk `.apk` package support
- Parallel package downloads with aggregate progress
- Package source installation, fuzzy search, multi-select and status filters
- Automatic firmware naming from the applied DTS model
- Explicit UBI capacity handling and automatic UBI growth thresholds
- Force SSH banner, LAN address and empty root password
- `固件明细.txt` output with MD5, size, model and installed luci-app packages

## Repository layout

- `_feedfix_source/` - Python source
- `tools/` - build and test helpers
- `sqfs-tools/`, `dts-tools/` - Windows helper binaries
- `repacker-source.zip` - packaged source snapshot

## Run

Install Python 3.12, then run from `_feedfix_source`:

```bat
python app.py
```

## Build

Install PyInstaller in the chosen Python environment, then from the repository root:

```bat
python tools/prepare_feedfix_build.py
cd _feedfix_build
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
