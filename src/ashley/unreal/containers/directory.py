"""Bounds-checked FIoDirectoryIndexResource traversal."""

from dataclasses import dataclass

from ashley.core.binary import FormatError, Reader
from ashley.unreal.containers.pak import count, fstring

INVALID = 0xFFFFFFFF


@dataclass(frozen=True)
class DirectoryEntry:
    path: str
    chunk_index: int


def read_directory(data: bytes, chunk_count: int) -> tuple[str, list[DirectoryEntry]]:
    reader = Reader(data)
    mount = fstring(reader)
    directories = [reader.unpack("4I") for _ in range(count(reader, 16))]
    files = [reader.unpack("3I") for _ in range(count(reader, 12))]
    strings = [fstring(reader) for _ in range(count(reader, 4))]
    if len(data) - reader.pos not in range(16):
        raise FormatError("Unexpected IoStore directory trailing bytes")
    if not directories:
        if files:
            raise FormatError("IoStore files without a root directory")
        return mount, []
    entries = []
    seen_directories, seen_files = set(), set()
    pending = [(0, "")]
    while pending:
        index, parent = pending.pop()
        if index >= len(directories) or index in seen_directories:
            raise FormatError("Invalid or cyclic IoStore directory link")
        seen_directories.add(index)
        name, child, sibling, file_index = directories[index]
        if name != INVALID and name >= len(strings):
            raise FormatError("IoStore directory string outside name table")
        path = parent + (strings[name] + "/" if name != INVALID else "")
        while file_index != INVALID:
            if file_index >= len(files) or file_index in seen_files:
                raise FormatError("Invalid or cyclic IoStore file link")
            seen_files.add(file_index)
            file_name, file_index, chunk = files[file_index]
            if file_name >= len(strings) or chunk >= chunk_count:
                raise FormatError("IoStore filename or chunk outside table")
            entries.append(DirectoryEntry(mount + path + strings[file_name], chunk))
        if sibling != INVALID:
            pending.append((sibling, parent))
        if child != INVALID:
            pending.append((child, path))
    if len(seen_files) != len(files) or len(seen_directories) != len(directories):
        raise FormatError("Unreachable IoStore directory records")
    paths = [entry.path.casefold() for entry in entries]
    if len(set(paths)) != len(paths):
        raise FormatError("Duplicate IoStore directory paths")
    return mount, entries
