"""Bounds-checked binary input. Invalid layouts are errors, never guessed fields."""

import struct


class FormatError(ValueError):
    pass


class Reader:
    def __init__(self, data: bytes, offset: int = 0):
        self.data = data
        self.pos = offset

    def take(self, size: int) -> bytes:
        if size < 0 or self.pos < 0 or size > len(self.data) - self.pos:
            raise FormatError(f"Read outside input at {self.pos:#x}, size {size:#x}")
        start = self.pos
        self.pos += size
        return self.data[start : self.pos]

    def unpack(self, fmt: str):
        values = struct.unpack("<" + fmt, self.take(struct.calcsize("<" + fmt)))
        return values[0] if len(values) == 1 else values
