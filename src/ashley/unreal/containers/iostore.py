"""IoStore v7 directories and verified compressed/encrypted chunk acquisition."""

import zlib
from functools import cached_property
from pathlib import Path

from ashley.core.binary import FormatError, Reader
from ashley.unreal.containers.coverage import RangeCoverage
from ashley.unreal.containers.directory import read_directory
from ashley.unreal.containers.pak import KeyRing, aes_decrypt, aligned


class IoStore:
    def __init__(self, path: Path, keys=None, oodle=None, max_chunk_size=512 * 1024 * 1024):
        self.path = Path(path)
        self.keys = keys or KeyRing()
        self.oodle = oodle
        self.max_chunk_size = max_chunk_size
        self.data = self.path.read_bytes()
        r = Reader(self.data)
        if r.take(16) != b"-==--==--==--==-":
            raise FormatError("Invalid IoStore magic")
        self.version = r.unpack("B")
        if self.version != 7:
            raise FormatError(f"TOC v{self.version} is not supported by the v7 profile")
        r.take(3)
        (
            header_size,
            count,
            blocks,
            block_stride,
            methods,
            name_len,
            self.block_size,
            directory_size,
            partitions,
        ) = r.unpack("9I")
        r.take(8)  # Container ID
        self.guid = r.take(16)
        self.flags = r.unpack("B")
        r.take(3)
        seeds = r.unpack("I")
        self.partition_size = r.unpack("Q")
        overflow = r.unpack("I")
        if header_size != 144 or block_stride != 12 or not self.block_size or not partitions:
            raise FormatError("Unsupported TOC layout")
        r.pos = header_size
        self.chunk_ids = [r.take(12) for _ in range(count)]
        self.locations = []
        for _ in range(count):
            raw = r.take(10)
            self.locations.append((int.from_bytes(raw[:5], "big"), int.from_bytes(raw[5:], "big")))
        r.take((seeds + overflow) * 4)
        self.blocks = []
        for _ in range(blocks):
            raw = r.take(12)
            self.blocks.append(
                (
                    int.from_bytes(raw[:5], "little"),
                    int.from_bytes(raw[5:8], "little"),
                    int.from_bytes(raw[8:11], "little"),
                    raw[11],
                )
            )
        self.methods = [r.take(name_len).split(b"\0")[0].decode("ascii") for _ in range(methods)]
        if self.flags & 4:
            signature_size = r.unpack("I")
            r.take(signature_size * 2 + blocks * 20)
        self.directory_data = r.take(directory_size)
        self.hashes = []
        for _ in range(count):
            self.hashes.append(r.take(32))
            r.take(1)
        if r.pos != len(self.data):
            raise FormatError("TOC v7 size mismatch")

    @cached_property
    def directory(self):
        if not self.directory_data:
            return "", []
        data = self.directory_data
        if self.flags & 2:
            data = aes_decrypt(data, self.keys.resolve(self.guid))
        return read_directory(data, len(self.chunk_ids))

    @cached_property
    def coverage(self):
        return {}

    def read_at(self, part: int, offset: int, size: int) -> bytes:
        path = (
            self.path.with_suffix(".ucas")
            if not part
            else self.path.with_name(f"{self.path.stem}_s{part}.ucas")
        )
        if offset < 0 or size < 0 or offset + size > path.stat().st_size:
            raise FormatError("UCAS range outside partition")
        if part not in self.coverage:
            self.coverage[part] = (
                RangeCoverage(path) if path.with_suffix(".ranges.json").exists() else None
            )
        if self.coverage[part] is not None:
            self.coverage[part].check(offset, size)
        with path.open("rb") as stream:
            stream.seek(offset)
            block = stream.read(size)
        if len(block) != size:
            raise FormatError("Truncated UCAS block")
        return block

    def decompress(self, data: bytes, size: int, method: int) -> bytes:
        if not method:
            result = data
        elif method > len(self.methods):
            raise FormatError(f"Compression method {method} requires a decoder")
        elif self.methods[method - 1].casefold() in ("zlib", "gzip"):
            try:
                result = zlib.decompress(data, 15 + 32)
            except zlib.error as error:
                raise FormatError("Invalid compressed IoStore block") from error
        elif self.methods[method - 1].casefold() == "oodle" and self.oodle:
            result = self.oodle(data, size)
        else:
            raise FormatError(f"Compression method {self.methods[method - 1]} requires a decoder")
        if len(result) != size:
            raise FormatError("IoStore decompressed block length mismatch")
        return result

    def read_block(self, index: int) -> bytes:
        stored_offset, compressed, uncompressed, method = self.blocks[index]
        if not 0 < uncompressed <= self.block_size or compressed <= 0:
            raise FormatError("Invalid compression block size")
        part, local = (
            divmod(stored_offset, self.partition_size)
            if self.partition_size
            else (0, stored_offset)
        )
        block = self.read_at(part, local, aligned(compressed) if self.flags & 2 else compressed)
        if self.flags & 2:
            block = aes_decrypt(block, self.keys.resolve(self.guid))
        return self.decompress(block[:compressed], uncompressed, method)

    def read_chunk(self, index: int) -> bytes:
        from blake3 import blake3

        if not 0 <= index < len(self.locations):
            raise FormatError("Chunk index outside TOC")
        if self.flags & 2:
            try:
                self.keys.resolve(self.guid)
            except FormatError as error:
                raise FormatError("Container is encrypted; a matching key is required") from error
        offset, length = self.locations[index]
        if length > self.max_chunk_size:
            raise FormatError("Chunk exceeds configured allocation limit")
        if not length:
            return b""
        first = offset // self.block_size
        last = (offset + length - 1) // self.block_size
        if last >= len(self.blocks):
            raise FormatError("Chunk block index outside TOC")
        result = bytearray()
        for bi in range(first, last + 1):
            block = self.read_block(bi)
            lo = max(0, offset - bi * self.block_size)
            hi = min(len(block), offset + length - bi * self.block_size)
            if hi < lo:
                raise FormatError("Invalid block slice")
            result.extend(block[lo:hi])
        if len(result) != length:
            raise FormatError("Chunk length mismatch")
        if blake3(result).digest()[:20] + bytes(12) != self.hashes[index]:
            raise FormatError("Legacy FIoChunkHash BLAKE3-160 mismatch")
        return bytes(result)

    def script_objects(self) -> bytes:
        matches = [i for i, cid in enumerate(self.chunk_ids) if cid[11] == 5]
        if len(matches) != 1:
            raise FormatError(f"Expected one ScriptObjects chunk, found {len(matches)}")
        return self.read_chunk(matches[0])
