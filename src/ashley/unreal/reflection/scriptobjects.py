"""Serialized NameBatch and FScriptObjectEntry (not runtime FNamePool)."""

from collections import Counter

from ashley.core.binary import FormatError, Reader

NULL = 0xFFFFFFFFFFFFFFFF


def parse_name_batch(reader: Reader) -> list[str]:
    count = reader.unpack("I")
    if not count:
        return []
    size, _hash_version = reader.unpack("IQ")
    reader.take(count * 8)
    headers = reader.take(count * 2)
    raw = Reader(reader.take(size))
    names = []
    for i in range(count):
        first, second = headers[2 * i : 2 * i + 2]
        length = ((first & 0x7F) << 8) | second
        if not 0 < length < 1024:
            raise FormatError("Invalid serialized name length")
        wide = bool(first & 0x80)
        try:
            names.append(
                raw.take(length * (2 if wide else 1)).decode("utf-16le" if wide else "utf-8")
            )
        except UnicodeDecodeError as e:
            raise FormatError("Invalid serialized name encoding") from e
    if raw.pos != size:
        raise FormatError("NameBatch string-byte count mismatch")
    return names


def parse_script_objects(data: bytes) -> dict:
    reader = Reader(data)
    names = parse_name_batch(reader)
    count = reader.unpack("I")
    if count * 32 != len(data) - reader.pos:
        raise FormatError("Script-object entry count/size mismatch")
    entries = []
    by_id = {}
    for _ in range(count):
        mapped, number, global_id, outer, cdo_class = reader.unpack("IIQQQ")
        name_index = mapped & 0x3FFFFFFF
        if mapped >> 30 != 2 or name_index >= len(names) or global_id >> 62 != 1:
            raise FormatError("Invalid global mapped name or script-object ID")
        name = names[name_index] + (f"_{number - 1}" if number else "")
        entry = {
            "id": f"{global_id:016x}",
            "outer_id": f"{outer:016x}" if outer != NULL else None,
            "cdo_class_id": f"{cdo_class:016x}" if cdo_class != NULL else None,
            "name": name,
            "name_index": name_index,
            "name_number": number,
        }
        if entry["id"] in by_id:
            raise FormatError("Duplicate script-object ID")
        by_id[entry["id"]] = entry
        entries.append(entry)
    visiting = set()

    def path(entry):
        if "path" in entry:
            return entry["path"]
        if entry["id"] in visiting:
            raise FormatError("Cycle in script-object outer chain")
        visiting.add(entry["id"])
        outer = entry["outer_id"]
        if outer is not None:
            if outer not in by_id:
                raise FormatError(f"Unknown outer {outer}")
            parent = by_id[outer]
            separator = "." if parent["outer_id"] is None else ":"
            result = path(parent) + separator + entry["name"]
        else:
            result = entry["name"]
        visiting.remove(entry["id"])
        entry["path"] = result
        return result

    for e in entries:
        path(e)
        if e["cdo_class_id"] is not None and e["cdo_class_id"] not in by_id:
            raise FormatError("Unresolved CDO class index")
    class_ids = {e["cdo_class_id"] for e in entries if e["cdo_class_id"] is not None}
    for e in entries:
        e["kind"] = (
            "package"
            if e["outer_id"] is None
            else "class"
            if e["id"] in class_ids
            else "default_object"
            if e["cdo_class_id"]
            else "object"
        )
        e["kind_basis"] = (
            "package_root"
            if e["outer_id"] is None
            else "referenced_by_cdo"
            if e["id"] in class_ids
            else "cdo_class_index"
            if e["cdo_class_id"]
            else "unspecified_in_script_table"
        )
    return {
        "name_count": len(names),
        "object_count": count,
        "names": names,
        "objects": entries,
        "kind_counts": dict(Counter(e["kind"] for e in entries)),
    }
