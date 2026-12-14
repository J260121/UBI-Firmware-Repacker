"""Shim serialization."""


def load_der_public_key(data):
    raise NotImplementedError("此版本未内置 RSA 公钥解析（FIT 签名校验不可用）")


def load_pem_public_key(data):
    raise NotImplementedError("此版本未内置 RSA 公钥解析（FIT 签名校验不可用）")
