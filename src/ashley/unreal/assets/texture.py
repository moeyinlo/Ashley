"""Deserialize cooked Texture2D platform data without executing game code."""

from dataclasses import dataclass

from ashley.core.binary import FormatError, Reader
from ashley.unreal.assets.zen import ZenPackage, read_bool, read_name, read_properties
from ashley.unreal.containers.pak import fstring


@dataclass(frozen=True)
class TextureMip:
    width: int
    height: int
    depth: int
    data: bytes
    bulk_flags: int


@dataclass(frozen=True)
class Texture:
    name: str
    pixel_format: str
    width: int
    height: int
    first_mip: int
    mips: tuple[TextureMip, ...]
    properties: list[dict]


def _bulk_data(reader, package, payloads):
    index = reader.unpack("i")
    if not 0 <= index < len(package.bulk):
        raise FormatError("Texture mip bulk index outside Zen table")
    entry = package.bulk[index]
    if entry.size > 512 * 1024 * 1024:
        raise FormatError("Texture bulk exceeds allocation limit")
    if entry.flags & (2 | 16 | 32 | 8192 | 16384 | 32768):
        raise FormatError(f"Unsupported texture bulk flags {entry.flags:#x}")
    if entry.flags & 64 or entry.flags in (0, 1 << 18):
        return reader.take(entry.size), entry.flags
    chunk_type = 3 if entry.flags & 2048 else 4 if entry.flags & 4096 else 2
    if not entry.flags & 256:
        raise FormatError("Unsupported non-inline texture bulk location")
    if entry.cooked_index:
        raise FormatError("Non-default cooked bulk index is not supported")
    payload = payloads(chunk_type)
    offset = 0 if len(payload) == entry.size else entry.offset
    return Reader(payload, offset).take(entry.size), entry.flags


def _platform(reader, package, payloads):
    start = reader.pos
    format_name = read_name(reader, package.names)
    if not format_name.startswith("PF_"):
        raise FormatError("Texture platform data has no pixel format")
    skip_position = reader.pos
    skip_size = reader.unpack("q")
    end = skip_position + skip_size
    if end <= reader.pos or end > len(reader.data) - 8:
        raise FormatError("Texture platform skip offset outside export")
    if reader.unpack("B"):
        raise FormatError("Derived-data texture storage is not supported")
    reader.take(15)
    width, height, packed = reader.unpack("iiI")
    if not 0 < width <= 32768 or not 0 < height <= 32768 or packed != 1:
        raise FormatError("Unsupported texture size, array, CPU copy or optional data")
    if fstring(reader) != format_name:
        raise FormatError("Texture platform FName/FString pixel formats disagree")
    first_mip, count = reader.unpack("ii")
    if first_mip < 0 or not 0 < count <= 32:
        raise FormatError("Invalid texture mip range")
    mips = []
    for level in range(count):
        data, flags = _bulk_data(reader, package, payloads)
        x, y, z = reader.unpack("iii")
        if (x, y, z) != (max(1, width >> level), max(1, height >> level), 1):
            raise FormatError("Texture mip dimensions disagree with platform dimensions")
        mips.append(TextureMip(x, y, z, data, flags))
    if read_bool(reader):
        raise FormatError("Virtual textures are not supported")
    if reader.pos != end:
        raise FormatError(f"Texture platform consumed {reader.pos - start}, expected {end - start}")
    if read_name(reader, package.names) != "None":
        raise FormatError("Multiple cooked texture platforms are not supported")
    if reader.pos != len(reader.data):
        raise FormatError("Unexpected trailing Texture2D export data")
    return format_name, width, height, first_mip, tuple(mips)


def read_texture(package: ZenPackage, export, payloads=None) -> Texture:
    if package.flags & 0x2000:
        raise FormatError("Unversioned properties require a matching schema")
    reader = Reader(package.data[export.offset : export.offset + export.size])
    properties = read_properties(reader, package.names)
    if not export.flags & 0x10 and read_bool(reader):
        reader.take(16)
    texture_strip, texture_class_strip, image_strip, image_class_strip = reader.unpack("4B")
    if not texture_strip & 1 or not image_strip & 1 or texture_class_strip or image_class_strip:
        raise FormatError("Unsupported unstripped/editor texture data")
    if not read_bool(reader) or not read_bool(reader):
        raise FormatError("Texture must contain cooked serialized mip data")
    if payloads is None:

        def payloads(_chunk_type):
            raise FormatError("Texture requires an external bulk chunk")

    pixel_format, width, height, first_mip, mips = _platform(reader, package, payloads)
    return Texture(export.name, pixel_format, width, height, first_mip, mips, properties)
