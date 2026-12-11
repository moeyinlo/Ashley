"""Offline Oodle block adapter: our open-source shim or an installed Oodle SDK DLL."""

import ctypes
from pathlib import Path

from ashley.core.binary import FormatError


class OodleDecoder:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.library = ctypes.CDLL(str(self.path))
        if hasattr(self.library, "sp_oodle_decompress"):
            self.function = self.library.sp_oodle_decompress
            self.function.argtypes = [
                ctypes.c_void_p,
                ctypes.c_size_t,
                ctypes.c_void_p,
                ctypes.c_size_t,
            ]
            self.function.restype = ctypes.c_ssize_t
            self.shim = True
        elif hasattr(self.library, "OodleLZ_Decompress"):
            self.function = self.library.OodleLZ_Decompress
            self.function.argtypes = [
                ctypes.c_void_p,
                ctypes.c_ssize_t,
                ctypes.c_void_p,
                ctypes.c_ssize_t,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_void_p,
                ctypes.c_ssize_t,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_ssize_t,
                ctypes.c_int,
            ]
            self.function.restype = ctypes.c_ssize_t
            self.shim = False
        else:
            raise FormatError("Library exports neither sp_oodle_decompress nor OodleLZ_Decompress")

    def __call__(self, data, size):
        source = ctypes.create_string_buffer(data)
        target = ctypes.create_string_buffer(size)
        args = (source, len(data), target, size)
        result = (
            self.function(*args)
            if self.shim
            else self.function(*args, 1, 0, 0, None, 0, None, None, None, 0, 3)
        )
        if result != size:
            raise FormatError(f"Oodle output length mismatch: expected {size}, returned {result}")
        return target.raw
