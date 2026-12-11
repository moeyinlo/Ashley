"""Offline table discovery/export; explicit Pak ordering records all overrides."""

import fnmatch
import hashlib
from pathlib import Path, PurePosixPath

from ashley.content.tables import TableDecoder
from ashley.core.binary import FormatError
from ashley.core.files import write_json
from ashley.unreal.containers.pak import Pak


def selected(name, patterns):
    return any(
        fnmatch.fnmatchcase(name.lower().lstrip("/"), p.lower().lstrip("/")) for p in patterns
    )


def safe_relative(name):
    path = PurePosixPath(name.lstrip("/"))
    if not path.parts or any(
        part in (".", "..") or ":" in part or "\\" in part for part in path.parts
    ):
        raise FormatError(f"Unsafe archive path: {name}")
    return Path(*path.parts)


# Keep each table export and its provenance/validation receipt in one transaction.
# pylint: disable-next=too-many-locals
def export_configs(paks, keys, output, temp_dir, oodle=None, patterns=None, bytes_mode="utf8"):
    output = Path(output).resolve()
    temp_dir = Path(temp_dir).resolve()
    paths = [Path(p).resolve() for p in paks]
    for source in paths:
        if output == source or source.parent == output or source.parent in output.parents:
            raise FormatError("Config output must be outside the inspected Pak directory")
    patterns = list(patterns or ("*",))
    decoder = TableDecoder(temp_dir, bytes_mode)
    archives = []
    sources = {}
    overrides = []
    for path in paths:
        try:
            pak = Pak(path, keys, oodle)
        except (FormatError, OSError, UnicodeError) as exc:
            archives.append({"path": str(path), "error": str(exc)})
            continue
        archives.append(
            {
                "path": str(path),
                "bytes": pak.length,
                "mount": pak.mount,
                "key_guid_serialized": pak.guid.hex(),
                "files": pak.file_count,
                "version": pak.version,
                "index_sha1_verified": pak.index_sha1,
                "directory_sha1_verified": pak.directory_sha1,
            }
        )
        for name in pak.files:
            if name.lower().endswith(".data") and selected(name, patterns):
                relative = safe_relative(name).as_posix()
                if relative in sources:
                    overrides.append(
                        {
                            "name": relative,
                            "previous": str(sources[relative][0].path),
                            "replacement": str(path),
                        }
                    )
                sources[relative] = (pak, name)
    output.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": 1,
        "kind": "ashley_tabledata_json",
        "complete": False,
        "source_paks": archives,
        "patterns": patterns,
        "pak_order": "Explicit CLI order; later Pak overrides the same relative path",
        "overrides": overrides,
        "bytes_mode": bytes_mode,
        "scalar_policy": (
            "Protobuf JSON: int64/uint64 as decimal strings; optional field presence preserved"
        ),
        "bytes_policy": "Printable UTF-8, otherwise {$base64: ...}"
        if bytes_mode == "utf8"
        else "Protobuf JSON base64",
        "tables": [],
        "errors": [archive for archive in archives if "error" in archive],
    }
    # Mark a rerun incomplete before modifying any existing exports.
    write_json(output / "tables-manifest.json", manifest)
    for relative, (pak, name) in sorted(sources.items()):
        try:
            data = pak.extract(name)
            table = decoder.decode(data)
            stem = safe_relative(relative).with_suffix("")
            json_path = (Path("tables") / stem).with_suffix(".json")
            schema_path = (Path("schemas") / stem).with_suffix(".proto")
            descriptor_path = (Path("descriptors") / stem).with_suffix(".pb")
            for child in (schema_path, descriptor_path):
                (output / child).parent.mkdir(parents=True, exist_ok=True)
            write_json(output / json_path, table.pop("rows"))
            (output / schema_path).write_text(table.pop("schema"), encoding="utf-8")
            (output / descriptor_path).write_bytes(table.pop("descriptor"))
            manifest["tables"].append(
                {
                    "name": relative,
                    "pak": str(pak.path),
                    "json": json_path.as_posix(),
                    "schema": schema_path.as_posix(),
                    "descriptor": descriptor_path.as_posix(),
                    "envelope_sha256": hashlib.sha256(data).hexdigest(),
                    "envelope_bytes": len(data),
                    "stored_payload_sha1_verified": True,
                    **table,
                }
            )
        except (FormatError, OSError, UnicodeError) as exc:
            manifest["errors"].append({"name": relative, "pak": str(pak.path), "error": str(exc)})
    if not sources:
        manifest["errors"].append({"error": "No matching .data files in selected Pak containers"})
    manifest["complete"] = not manifest["errors"]
    manifest["table_count"] = len(manifest["tables"])
    manifest["row_count"] = sum(t["row_count"] for t in manifest["tables"])
    write_json(output / "tables-manifest.json", manifest)
    return manifest
