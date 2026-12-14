"""Shim algorithms."""


class _AES:
    name = "AES"
    block_size = 128
    key_sizes = (128, 192, 256)


AES = _AES()
