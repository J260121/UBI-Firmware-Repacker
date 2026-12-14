"""Shim padding."""


class PKCS1v15:
    pass


class PSS:
    def __init__(self, mgf=None, salt_length=None):
        self.mgf = mgf
        self.salt_length = salt_length
