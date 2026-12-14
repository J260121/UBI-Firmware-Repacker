"""Minimal cryptography shim: enough for imports; real crypto is unavailable."""


class InvalidSignature(Exception):
    pass
