"""Bounds-checked UE Pak v11 reader with verified AES indexes and payloads.

Layouts follow FPakInfo, FPakEntry and FPakFile::DecodePakEntry. This reader
requires a full directory index; it does not guess filenames from path hashes.
"""

import hashlib
import json
import zlib
from dataclasses import dataclass
from pathlib import Path

from ashley.core.binary import FormatError, Reader


def aligned(size):
    return (size + 15) & ~15


def aes_decrypt(data, key):
    if len(data) % 16 or key is None or len(key) != 32:
        raise FormatError("AES-256 ECB requires a 32-byte key and aligned ciphertext")
    from ashley.crypto.aes import decrypt_ecb

    return decrypt_ecb(data, key)


def checked_hash(data, expected, label):
    actual = hashlib.sha1(data).digest()
    if actual != expected:
        raise FormatError(f"{label} SHA-1 mismatch (wrong key, corruption, or unsupported layout)")


def fstring(reader):
    length = reader.unpack("i")
    if length == 0:
        return ""
    raw = reader.take(abs(length) * (2 if length < 0 else 1))
    terminator = b"\0\0" if length < 0 else b"\0"
    if not raw.endswith(terminator):
        raise FormatError("Unterminated Pak FString")
    return raw[: -len(terminator)].decode("utf-16le" if length < 0 else "utf-8")


def count(reader, minimum_size=1):
    value = reader.unpack("i")
    if value < 0 or value > (len(reader.data) - reader.pos) // minimum_size:
        raise FormatError(f"Invalid Pak array count {value}")
    return value


class KeyRing:
    def __init__(self, default=None, guids=None):
        self.default = self._key(default) if default else None
        self.guids = {self.normalize(k): self._key(v) for k, v in (guids or {}).items()}

    @staticmethod
    def _key(value):
        try:
            key = bytes.fromhex(value.removeprefix("0x")) if isinstance(value, str) else value
        except ValueError as exc:
            raise FormatError("Invalid AES key hex") from exc
        if len(key) != 32:
            raise FormatError("Expected a 256-bit AES key")
        return key

    @staticmethod
    def normalize(value):
        # GUIDs use serialized 16-byte hex, NOT host UUID byte ordering.
        value = value.replace("-", "").lower()
        if len(value) != 32 or any(c not in "0123456789abcdef" for c in value):
            raise FormatError("Key GUID must be 16 serialized bytes in hex")
        return value

    @classmethod
    def load(cls, path):
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(data.get("default_key"), data.get("guid_keys", {}))

    def resolve(self, guid):
        key = self.default if not any(guid) else self.guids.get(guid.hex())
        if key is None:
            raise FormatError(f"No AES key for serialized Pak GUID {guid.hex()}")
        return key


@dataclass(frozen=True)
class Entry:
    offset: int
    size: int
    raw_size: int
    method: int
    flags: int
    block_size: int
    blocks: tuple
    digest: bytes = b""

    @property
    def header_size(self):
        return 53 if not self.method else 57 + 16 * len(self.blocks)

    @property
    def encrypted(self):
        return bool(self.flags & 1)


def serialized_entry(reader):
    offset, size, raw_size, method = reader.unpack("QQQI")
    digest = reader.take(20)
    blocks = tuple(reader.unpack("QQ") for _ in range(count(reader, 16))) if method else ()
    flags, block_size = reader.unpack("BI")
    return Entry(offset, size, raw_size, method, flags, block_size, blocks, digest)


def encoded_entry(data, location):
    r = Reader(data, location)
    bits = r.unpack("I")
    block_size = r.unpack("I") if bits & 63 == 63 else (bits & 63) << 11
    method = (bits >> 23) & 63
    offset = r.unpack("I" if bits & (1 << 31) else "Q")
    raw_size = r.unpack("I" if bits & (1 << 30) else "Q")
    size = r.unpack("I" if bits & (1 << 29) else "Q") if method else raw_size
    encrypted = bool(bits & (1 << 22))
    n = (bits >> 6) & 65535
    block_size = raw_size if n == 1 else block_size if n else 0
    blocks = []
    start = 57 + 16 * n
    for _ in range(n):
        length = size if n == 1 and not encrypted else r.unpack("I")
        blocks.append((start, start + length))
        start += aligned(length) if encrypted else length
    if bool(n) != bool(method) or n and not block_size:
        raise FormatError("Inconsistent compressed Pak entry")
    return Entry(offset, size, raw_size, method, int(encrypted), block_size, tuple(blocks))


# These attributes represent verified on-disk Pak header and index fields.
# pylint: disable-next=too-many-instance-attributes
class Pak:
    def __init__(self, path, keys=None, oodle=None, max_file_size=512 * 1024 * 1024):
        self.path = Path(path).resolve()
        self.length = self.path.stat().st_size
        self.keys = keys or KeyRing()
        self.oodle = oodle
        self.max_file_size = max_file_size
        if self.length < 221:
            raise FormatError("Truncated Pak footer")
        r = Reader(self.read_at(self.length - 221, 221))
        self.guid = r.take(16)
        self.encrypted_index = r.unpack("B")
        magic, self.version, offset, size = r.unpack("IIQQ")
        digest = r.take(20)
        self.methods = ["None"] + [r.take(32).split(b"\0", 1)[0].decode("ascii") for _ in range(5)]
        if magic != 0x5A6F12E1 or self.version != 11 or self.encrypted_index not in (0, 1):
            raise FormatError("Only UE Pak v11 with the standard 221-byte footer is supported")
        self.key = self.keys.resolve(self.guid) if self.encrypted_index else None
        self.index_sha1 = digest.hex()
        primary = self.read_index(offset, size, digest, "primary index")
        r = Reader(primary)
        self.mount = fstring(r)
        self.file_count = r.unpack("i")
        self.path_hash_seed = r.unpack("Q")
        indexes = []
        for _ in range(2):
            present = r.unpack("I")
            if present not in (0, 1):
                raise FormatError("Invalid secondary index flag")
            indexes.append((r.unpack("Q"), r.unpack("Q"), r.take(20)) if present else None)
        self.encoded = r.take(count(r))
        self.non_encoded = [serialized_entry(r) for _ in range(count(r, 53))]
        if indexes[1] is None:
            if self.file_count == 0 and not self.encoded and not self.non_encoded:
                self.directory_sha1 = None
                self.files = {}
                return
            raise FormatError("Pak lacks a full directory index; filename discovery unavailable")
        self.directory_sha1 = indexes[1][2].hex()
        directory = Reader(self.read_index(*indexes[1], "full directory index"))
        self.files = {}
        for _ in range(count(directory, 8)):
            folder = fstring(directory)
            for _ in range(count(directory, 8)):
                name = folder + fstring(directory)
                location = directory.unpack("i")
                if name in self.files:
                    raise FormatError(f"Duplicate Pak path: {name}")
                self.files[name] = location
        if len(self.files) != self.file_count:
            raise FormatError("Pak directory/file count mismatch")

    def read_at(self, offset, size):
        if offset < 0 or size < 0 or offset > self.length - size:
            raise FormatError("Read outside Pak file")
        with self.path.open("rb") as stream:
            stream.seek(offset)
            data = stream.read(size)
        if len(data) != size:
            raise FormatError("Truncated Pak read")
        return data

    def read_index(self, offset, size, digest, label):
        data = self.read_at(offset, size)
        if self.encrypted_index:
            data = aes_decrypt(data, self.key)
        checked_hash(data, digest, label)
        return data

    def entry(self, name):
        location = self.files[name]
        if location in (-2147483648, 2147483647):
            raise FormatError(f"Deleted/invalid entry: {name}")
        if location >= 0:
            return encoded_entry(self.encoded, location)
        index = -location - 1
        if index >= len(self.non_encoded):
            raise FormatError("Non-encoded entry index out of bounds")
        return self.non_encoded[index]

    def extract(self, name):
        entry = self.entry(name)
        if entry.raw_size > self.max_file_size or entry.flags & ~1:
            raise FormatError("Oversized, deleted, or unsupported Pak entry")
        header = serialized_entry(Reader(self.read_at(entry.offset, entry.header_size)))
        if (
            entry.size,
            entry.raw_size,
            entry.method,
            entry.flags,
            entry.block_size,
            entry.blocks,
        ) != (
            header.size,
            header.raw_size,
            header.method,
            header.flags,
            header.block_size,
            header.blocks,
        ):
            raise FormatError("Pak file header disagrees with verified index")
        # Pak payload hash covers stored bytes, including encryption (not plaintext).
        checked_hash(
            self.read_at(entry.offset + entry.header_size, entry.size),
            header.digest,
            "stored payload",
        )
        key = self.key or (self.keys.resolve(self.guid) if entry.encrypted else None)
        if not entry.method:
            data = self.read_at(
                entry.offset + entry.header_size,
                aligned(entry.size) if entry.encrypted else entry.size,
            )
            return (aes_decrypt(data, key) if entry.encrypted else data)[: entry.raw_size]
        if entry.method >= len(self.methods):
            raise FormatError("Pak compression method index out of bounds")
        method = self.methods[entry.method].lower()
        result = []
        remaining = entry.raw_size
        end = entry.header_size
        for start, stop in entry.blocks:
            if start != end or stop < start:
                raise FormatError("Non-contiguous/invalid compression block")
            length = stop - start
            stored = aligned(length) if entry.encrypted else length
            if start + stored > entry.header_size + (
                aligned(entry.size) if entry.encrypted else entry.size
            ):
                raise FormatError("Compression block exceeds entry payload")
            block = self.read_at(entry.offset + start, stored)
            block = (aes_decrypt(block, key) if entry.encrypted else block)[:length]
            expected = min(remaining, entry.block_size)
            if expected <= 0:
                raise FormatError("Too many compressed blocks")
            if method == "oodle":
                if self.oodle is None:
                    raise FormatError("Oodle decoder required; pass --oodle-library")
                block = self.oodle(block, expected)
            elif method in ("zlib", "gzip"):
                decoder = zlib.decompressobj(31 if method == "gzip" else 15)
                block = decoder.decompress(block, expected + 1)
                if not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
                    raise FormatError("Invalid compressed block boundary")
            else:
                raise FormatError(f"Unsupported Pak compression method: {method}")
            if len(block) != expected:
                raise FormatError("Decompressed block size mismatch")
            result.append(block)
            remaining -= len(block)
            end = start + stored
        if remaining:
            raise FormatError("Incomplete compressed file")
        return b"".join(result)
