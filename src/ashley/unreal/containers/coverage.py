"""Validate optional SHA-256 receipts for partially acquired container files."""

import hashlib
from pathlib import Path

from ashley.core.binary import FormatError
from ashley.core.files import read_json


class RangeCoverage:
    def __init__(self, path: Path):
        self.path = path
        receipt = read_json(path.with_suffix(".ranges.json"))
        if receipt["size"] != path.stat().st_size:
            raise FormatError("Range receipt file size mismatch")
        self.ranges = sorted(receipt["ranges"], key=lambda item: item["start"])
        self.verified = set()
        previous = 0
        for item in self.ranges:
            start, stop = item["start"], item["stop"]
            if not 0 <= previous <= start < stop <= receipt["size"]:
                raise FormatError("Invalid or overlapping acquisition ranges")
            previous = stop

    def check(self, offset: int, size: int):
        stop = offset + size
        cursor = offset
        with self.path.open("rb") as stream:
            for index, item in enumerate(self.ranges):
                start, end = item["start"], item["stop"]
                if end <= cursor:
                    continue
                if start > cursor:
                    break
                if index not in self.verified:
                    stream.seek(start)
                    data = stream.read(end - start)
                    if hashlib.sha256(data).hexdigest() != item["sha256"]:
                        raise FormatError(f"Acquired range SHA-256 mismatch: {self.path.name}")
                    self.verified.add(index)
                cursor = min(stop, end)
                if cursor == stop:
                    return
        raise FormatError(f"Unacquired container range: {self.path.name} {offset:#x}+{size:#x}")
