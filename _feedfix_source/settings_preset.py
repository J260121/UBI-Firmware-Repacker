"""Portable presets for the firmware customization dialog."""
from dataclasses import asdict, dataclass, field, fields
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from customize import Options
from ubi import require

FORMAT = "ubi-firmware-repacker-settings"
VERSION = 1
MAX_SIZE = 256 * 1024
OPTION_TYPES = {item.name: type(item.default) for item in fields(Options)
                if item.name != "trust_scripts"}


def last_preset_path():
    if os.name == "nt":
        directory = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        directory = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return directory / "UBI Firmware Repacker" / "last-settings.json"


@dataclass(frozen=True)
class Preset:
    options: Options = field(default_factory=Options)
    filename: str = ""

    def __post_init__(self):
        require(not any(c in '<>:"/\\|?*' or ord(c) < 32 for c in self.filename)
                and not self.filename.endswith("."), "导出文件名前缀包含非法字符。")
        require(all(isinstance(name, str) and name.strip() and "\0" not in name and
                    name.splitlines() == [name] for name in self.options.ssids), "SSID 格式无效。")

    @classmethod
    def read(cls, path):
        with path.open("rb") as source:
            raw = source.read(MAX_SIZE + 1)
        require(len(raw) <= MAX_SIZE, "设置预设文件过大。")
        try:
            record = json.loads(raw.decode("utf-8-sig"))
        except (ValueError, RecursionError):
            require(False, "无法读取设置预设，请检查 JSON 文件格式。")
        require(isinstance(record, dict) and record.get("format") == FORMAT,
                "请选择本工具导出的 JSON 设置预设。")
        require(type(record.get("version")) is int and record["version"] == VERSION,
                "此版本的工具无法读取该设置预设。")
        filename = record.get("filename")
        options = record.get("options")
        require(isinstance(filename, str) and isinstance(options, dict) and set(options) == set(OPTION_TYPES),
                "设置预设缺少字段或包含未知字段。")
        ssids = options.get("ssids")
        require(isinstance(ssids, list), "预设中的 SSID 格式无效。")
        options["ssids"] = tuple(ssids)
        require(all(type(options[name]) is expected for name, expected in OPTION_TYPES.items()),
                "设置预设中的字段类型无效。")
        return cls(Options(**options), filename)

    def write(self, path):
        options = asdict(self.options)
        options.pop("trust_scripts")
        record = {"format": FORMAT, "version": VERSION, "filename": self.filename, "options": options}
        data = (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        require(len(data) <= MAX_SIZE, "设置预设文件过大。")
        output = NamedTemporaryFile(dir=path.parent, prefix=".ubi-settings-", delete=False)
        temporary = Path(output.name)
        try:
            with output:
                output.write(data)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
