"""Minimal lz4 shim (import-only; 不支持的压缩会抛出清晰错误)。"""


class _Frame:
    @staticmethod
    def decompress(data, **kwargs):
        raise NotImplementedError("此版本未内置 LZ4 解压（极少见，请改用 xz/zstd 固件）")

    @staticmethod
    def compress(data, **kwargs):
        raise NotImplementedError("此版本未内置 LZ4 压缩")


frame = _Frame()
