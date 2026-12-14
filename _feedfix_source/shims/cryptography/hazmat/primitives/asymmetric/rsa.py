"""Shim rsa."""


class RSAPublicKey:
    def verify(self, signature, data, padding, algorithm):
        raise NotImplementedError("此版本未内置 RSA 签名校验")


def generate_private_key(*args, **kwargs):
    raise NotImplementedError("此版本未内置 RSA 私钥生成")
