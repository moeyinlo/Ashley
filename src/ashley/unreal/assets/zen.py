"""UE 5.4 Zen package headers, bulk lookup tables and versioned property tags."""

from dataclasses import dataclass

from ashley.core.binary import FormatError, Reader
from ashley.unreal.reflection.scriptobjects import parse_name_batch


def read_name(reader: Reader, names: list[str]) -> str:
    index, number = reader.unpack("II")
    if index >= len(names):
        raise FormatError("Package FName outside name table")
    return names[index] + (f"_{number - 1}" if number else "")


def read_bool(reader: Reader) -> bool:
    value = reader.unpack("I")
    if value not in (0, 1):
        raise FormatError("Invalid serialized UE boolean")
    return bool(value)


@dataclass(frozen=True)
class BulkEntry:
    offset: int
    size: int
    flags: int
    cooked_index: int


@dataclass(frozen=True)
class ZenExport:
    name: str
    offset: int
    size: int
    class_index: int
    flags: int


@dataclass(frozen=True)
class ZenSummary:
    versioned: int
    header_size: int
    name_index: int
    name_number: int
    flags: int
    cooked_size: int
    hashes: int
    imports: int
    exports: int
    bundles: int
    dependencies: int
    dependency_entries: int
    imported_names: int

    @classmethod
    def read(cls, reader):
        summary = cls(*reader.unpack("13I"))
        offsets = [
            reader.pos,
            summary.hashes,
            summary.imports,
            summary.exports,
            summary.bundles,
            summary.dependencies,
            summary.dependency_entries,
            summary.imported_names,
            summary.header_size,
            len(reader.data),
        ]
        if offsets != sorted(offsets) or (summary.bundles - summary.exports) % 72:
            raise FormatError("Invalid UE 5.4 Zen header offsets")
        if summary.versioned != 1:
            raise FormatError("Texture exporter requires a versioned UE 5.4 Zen package")
        return summary


def _read_bulk(reader, hashes_offset):
    padding = reader.unpack("Q")
    reader.take(padding)
    bulk_size = reader.unpack("Q")
    if bulk_size % 32 or reader.pos + bulk_size != hashes_offset:
        raise FormatError("Invalid Zen bulk data table size")
    result = []
    for _ in range(bulk_size // 32):
        offset, _duplicate, size, flags, cooked_index = reader.unpack("QQQIB")
        reader.take(3)
        result.append(BulkEntry(offset, size, flags, cooked_index))
    return result


def _read_exports(reader, summary, names):
    reader.pos = summary.exports
    result = []
    for _ in range((summary.bundles - summary.exports) // 72):
        start = reader.pos
        serial_offset, serial_size = reader.unpack("QQ")
        name = read_name(reader, names)
        _outer, class_index, _super, _template, _hash, flags = reader.unpack("5QI")
        reader.pos = start + 72
        offset = summary.header_size + serial_offset
        if offset > len(reader.data) or serial_size > len(reader.data) - offset:
            raise FormatError("Zen export outside package chunk")
        result.append(ZenExport(name, offset, serial_size, class_index, flags))
    return result


class ZenPackage:
    def __init__(self, data: bytes):
        self.data = data
        reader = Reader(data)
        summary = ZenSummary.read(reader)
        self.flags = summary.flags
        zen_version, _ue4_version, self.version, _licensee = reader.unpack("4I")
        if zen_version not in (2, 3) or self.version != 1012:
            raise FormatError(f"Unsupported Zen/package version: {zen_version}/{self.version}")
        custom_count = reader.unpack("I")
        reader.take(custom_count * 20)
        self.names = parse_name_batch(reader)
        if summary.name_index >> 30 or summary.name_index >= len(self.names):
            raise FormatError("Invalid package mapped name")
        self.name = self.names[summary.name_index]
        if summary.name_number:
            self.name += f"_{summary.name_number - 1}"
        self.bulk = _read_bulk(reader, summary.hashes)
        self.exports = _read_exports(reader, summary, self.names)


def read_properties(reader: Reader, names: list[str]) -> list[dict]:
    control = reader.unpack("B")
    if control:
        raise FormatError("Overridable class serialization requires an extended schema")
    properties = []
    while True:
        name = read_name(reader, names)
        if name == "None":
            return properties
        nodes = []
        pending = 1
        while pending:
            type_name = read_name(reader, names)
            children = reader.unpack("i")
            if children < 0 or children > 64 or len(nodes) > 128:
                raise FormatError("Invalid UE property type tree")
            nodes.append({"name": type_name, "children": children})
            pending += children - 1
        size, flags = reader.unpack("iB")
        if flags & 0xC0:
            raise FormatError("Unknown UE property tag flags")
        array_index = reader.unpack("I") if flags & 1 else 0
        guid = reader.take(16).hex() if flags & 2 else None
        if flags & 4:
            extensions = reader.unpack("B")
            if extensions & ~2:
                raise FormatError("Unsupported UE property extensions")
            if extensions & 2:
                reader.take(1)
                read_bool(reader)
        payload = reader.take(size)
        item = {
            "name": name,
            "type": nodes,
            "size": size,
            "flags": flags,
            "array_index": array_index,
            "guid": guid,
            "data_hex": payload.hex(),
        }
        if nodes[0]["name"] == "BoolProperty":
            item["value"] = bool(flags & 16)
        properties.append(item)
