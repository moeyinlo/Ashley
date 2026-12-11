"""Discover resources in a local Silver Palace installation."""

import re
import struct
from dataclasses import dataclass
from pathlib import Path

from ashley.content.oodle import OodleDecoder
from ashley.core.binary import FormatError


def container_guid(path):
    """Read just the GUID and format marker, without opening a payload file."""
    with path.open("rb") as stream:
        if path.suffix.casefold() == ".utoc":
            header = stream.read(80)
            if len(header) == 80 and header[:16] == b"-==--==--==--==-":
                return header[64:80]
        elif path.stat().st_size >= 221:
            stream.seek(-221, 2)
            footer = stream.read(25)
            if len(footer) == 25 and struct.unpack_from("<I", footer, 17)[0] == 0x5A6F12E1:
                return footer[:16]
    return None


def container_order(path, root):
    relative = path.relative_to(root).as_posix().casefold()
    patch = re.search(r"(?:_(\d+))?_p\.[^.]+$", relative)
    versions = re.findall(r"\d+(?:\.\d+){2,}", relative)
    return (
        "/saved/" in "/" + relative,
        patch is not None,
        tuple(int(part) for part in versions[-1].split(".")) if versions else (),
        int(patch[1] or 0) if patch else 0,
        relative,
    )


@dataclass(frozen=True)
class Installation:
    root: Path

    @classmethod
    def open(cls, directory):
        root = directory.resolve()
        if not (root / "SilverPalaceClient.exe").is_file():
            raise FormatError(f"Expected SilverPalaceClient.exe in {root}")
        return cls(root)

    def containers(self, suffix):
        paths = (
            path
            for path in self.root.rglob("*")
            if path.suffix.casefold() == suffix
            and path.is_file()
            and container_guid(path) == bytes(16)
        )
        return sorted(paths, key=lambda path: container_order(path, self.root))

    def oodle(self, library=None):
        if library:
            return OodleDecoder(library)
        local = (
            Path.cwd() / "build/oodle" / name
            for name in ("sp_oodle.dll", "libsp_oodle.dylib", "libsp_oodle.so")
        )
        candidates = sorted(
            (
                path
                for path in self.root.rglob("*")
                if path.is_file()
                and path.name.casefold().startswith(("oo2core", "liboo2core"))
                and path.suffix.casefold() in (".dll", ".so", ".dylib")
            ),
            reverse=True,
        )
        for path in [*(path for path in local if path.is_file()), *candidates]:
            try:
                return OodleDecoder(path)
            except (OSError, FormatError):
                continue
        return None
