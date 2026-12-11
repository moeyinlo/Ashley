"""AES-256 ECB without padding: cryptography, or Windows' built-in CNG.

The portable Pak auditor uses CNG on Windows without installing dependencies.
CNG API contract: https://learn.microsoft.com/windows/win32/api/bcrypt/nf-bcrypt-bcryptdecrypt
"""

import sys


def backend_name():
    if sys.platform == "win32":
        return "windows-bcrypt"
    return "cryptography"


def decrypt_ecb(data, key):
    if len(data) % 16 or len(key) != 32:
        raise ValueError("AES-256 ECB requires a 32-byte key and aligned input")
    if not data:
        return b""
    if sys.platform == "win32":
        return _windows_decrypt(data, key)
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    decryptor = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
    return decryptor.update(data) + decryptor.finalize()


def _windows_decrypt(data, key):
    import ctypes as c

    dll = c.WinDLL("bcrypt.dll")
    ptr, u32, status = c.c_void_p, c.c_uint32, c.c_int32
    signatures = {
        "BCryptOpenAlgorithmProvider": [c.POINTER(ptr), c.c_wchar_p, c.c_wchar_p, u32],
        "BCryptSetProperty": [ptr, c.c_wchar_p, ptr, u32, u32],
        "BCryptGetProperty": [ptr, c.c_wchar_p, ptr, u32, c.POINTER(u32), u32],
        "BCryptGenerateSymmetricKey": [ptr, c.POINTER(ptr), ptr, u32, ptr, u32, u32],
        "BCryptDecrypt": [ptr, ptr, u32, ptr, ptr, u32, ptr, u32, c.POINTER(u32), u32],
        "BCryptDestroyKey": [ptr],
        "BCryptCloseAlgorithmProvider": [ptr, u32],
    }
    for name, arguments in signatures.items():
        function = getattr(dll, name)
        function.argtypes = arguments
        function.restype = status

    def check(value, operation):
        if value < 0:
            raise OSError(f"{operation} failed: NTSTATUS=0x{value & 0xFFFFFFFF:08x}")

    algorithm, handle = ptr(), ptr()
    try:
        check(dll.BCryptOpenAlgorithmProvider(c.byref(algorithm), "AES", None, 0), "OpenAlgorithm")
        mode = c.create_unicode_buffer("ChainingModeECB")
        check(dll.BCryptSetProperty(algorithm, "ChainingMode", mode, c.sizeof(mode), 0), "SetMode")
        object_size, used = u32(), u32()
        check(
            dll.BCryptGetProperty(
                algorithm, "ObjectLength", c.byref(object_size), 4, c.byref(used), 0
            ),
            "GetObjectLength",
        )
        if used.value != 4 or not 0 < object_size.value <= 1024 * 1024:
            raise OSError("Unexpected CNG key object size")
        key_object = c.create_string_buffer(object_size.value)
        secret = c.create_string_buffer(key, len(key))
        check(
            dll.BCryptGenerateSymmetricKey(
                algorithm, c.byref(handle), key_object, len(key_object), secret, len(key), 0
            ),
            "GenerateKey",
        )
        source = c.create_string_buffer(data, len(data))
        target = c.create_string_buffer(len(data))
        check(
            dll.BCryptDecrypt(
                handle, source, len(data), None, None, 0, target, len(target), c.byref(used), 0
            ),
            "Decrypt",
        )
        if used.value != len(data):
            raise OSError("CNG returned an unexpected plaintext size")
        return target.raw
    finally:
        if handle.value:
            dll.BCryptDestroyKey(handle)
        if algorithm.value:
            dll.BCryptCloseAlgorithmProvider(algorithm, 0)


def self_test():
    # NIST SP 800-38A, F.1.6, AES-256 ECB first two blocks.
    key = bytes.fromhex("603deb1015ca71be2b73aef0857d77811f352c073b6108d72d9810a30914dff4")
    cipher = bytes.fromhex("f3eed1bdb5d2a03c064b5a7e3db181f8591ccb10d410ed26dc5ba74a31362870")
    plain = bytes.fromhex("6bc1bee22e409f96e93d7e117393172aae2d8a571e03ac9c9eb76fac45af8e51")
    if decrypt_ecb(cipher, key) != plain:
        raise OSError("AES-256 ECB self-test failed")
    return {
        "backend": backend_name(),
        "known_answer_test": "NIST-SP800-38A-AES256-ECB",
        "passed": True,
    }
