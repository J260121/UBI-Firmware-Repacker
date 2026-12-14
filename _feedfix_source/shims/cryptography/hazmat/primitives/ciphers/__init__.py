"""Shim: cipher objects raise until a real implementation is available."""

from . import algorithms, modes  # noqa: F401


class Cipher:
    def __init__(self, algorithm, mode):
        self.algorithm = algorithm
        self.mode = mode

    def decryptor(self):
        raise NotImplementedError("此版本未内置 AES 解密（UBIFS 加密镜像不支持）")

    def encryptor(self):
        raise NotImplementedError("此版本未内置 AES 加密")
