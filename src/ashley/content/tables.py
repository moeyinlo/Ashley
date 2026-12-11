"""SilverPalace TableData envelopes: embedded proto2 schema + array payload."""

import base64
import hashlib
import tempfile
from pathlib import Path

from ashley.core.binary import FormatError, Reader


def varint(reader):
    value = 0
    for shift in range(0, 70, 7):
        byte = reader.unpack("B")
        if shift == 63 and byte > 1:
            raise FormatError("Protobuf varint overflows uint64")
        value |= (byte & 127) << shift
        if not byte & 128:
            return value
    raise FormatError("Unterminated Protobuf varint")


def read_envelope(data):
    r = Reader(data)
    fields = {}
    string_list_fields = []
    while r.pos < len(data):
        tag = varint(r)
        number, wire = tag >> 3, tag & 7
        if wire != 2 or number not in (1, 2, 3) or number in fields:
            raise FormatError(
                f"Unsupported/duplicate TableData envelope field {number}, wire {wire}"
            )
        value = r.take(varint(r))
        if number == 3:
            name = value.decode("utf-8")
            if not name or name in string_list_fields:
                raise FormatError("Invalid/duplicate StringList field hint")
            string_list_fields.append(name)
        else:
            fields[number] = value
    if fields.keys() != {1, 2}:
        raise FormatError("TableData requires schema field 1 and payload field 2")
    schema = fields[1].decode("utf-8")
    if not schema or len(fields[1]) > 8 * 1024 * 1024:
        raise FormatError("Invalid/oversized embedded protobuf schema")
    return schema, fields[2], string_list_fields


def readable_bytes(data):
    try:
        value = data.decode("utf-8")
        if all(c.isprintable() or c in "\r\n\t" for c in value):
            return value
    except UnicodeDecodeError:
        pass
    return {"$base64": base64.b64encode(data).decode("ascii")}


def transform_bytes(message, standard, convert=readable_bytes):
    """Change only bytes representations; preserve protobuf JSON scalar semantics."""
    from google.protobuf.descriptor import FieldDescriptor as F

    result = dict(standard)
    for field, value in message.ListFields():
        name = field.name
        if field.type == F.TYPE_BYTES:
            result[name] = [convert(v) for v in value] if field.is_repeated else convert(value)
        elif field.type == F.TYPE_MESSAGE:
            if field.is_repeated and field.message_type.GetOptions().map_entry:
                value_field = field.message_type.fields_by_name["value"]
                if value_field.type == F.TYPE_BYTES:
                    result[name] = {str(k): convert(v) for k, v in value.items()}
                elif value_field.type == F.TYPE_MESSAGE:
                    result[name] = {
                        str(k): transform_bytes(v, standard[name][str(k)], convert)
                        for k, v in value.items()
                    }
            elif field.is_repeated:
                result[name] = [
                    transform_bytes(v, s, convert)
                    for v, s in zip(value, standard[name], strict=True)
                ]
            else:
                result[name] = transform_bytes(value, standard[name], convert)
    return result


class TableDecoder:
    def __init__(self, temp_dir, bytes_mode="utf8"):
        self.temp_dir = Path(temp_dir)
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        if bytes_mode not in ("utf8", "base64"):
            raise FormatError("bytes_mode must be utf8 or base64")
        self.bytes_mode = bytes_mode
        self.cache = {}

    def compile(self, schema):
        from google.protobuf import descriptor_pb2, descriptor_pool, message_factory
        from grpc_tools import protoc

        digest = hashlib.sha256(schema.encode("utf-8")).hexdigest()
        if digest in self.cache:
            return self.cache[digest]
        with tempfile.TemporaryDirectory(prefix="sp-proto-", dir=self.temp_dir) as directory:
            root = Path(directory)
            (root / "table.proto").write_text(schema, encoding="utf-8")
            target = root / "table.desc"
            status = protoc.main(
                [
                    "ashley-tabledata",
                    f"-I{root}",
                    "--include_imports",
                    f"--descriptor_set_out={target}",
                    "table.proto",
                ]
            )
            if status:
                raise FormatError(f"Embedded schema compilation failed: protoc status {status}")
            descriptor_bytes = target.read_bytes()
        descriptors = descriptor_pb2.FileDescriptorSet.FromString(descriptor_bytes)
        pool = descriptor_pool.DescriptorPool()
        for file in descriptors.file:
            pool.Add(file)
        file = pool.FindFileByName("table.proto")
        candidates = [m for m in file.message_types_by_name.values() if m.name.endswith("_ARRAY")]
        if len(candidates) != 1:
            raise FormatError("Expected exactly one embedded *_ARRAY message")
        descriptor = candidates[0]
        fields = descriptor.fields
        if (
            len(fields) != 1
            or fields[0].name != "items"
            or not fields[0].is_repeated
            or fields[0].type != fields[0].TYPE_MESSAGE
        ):
            raise FormatError("Unsupported TableData array message shape")
        result = (message_factory.GetMessageClass(descriptor), descriptor_bytes, digest)
        self.cache[digest] = result
        return result

    def decode(self, data):
        from google.protobuf import json_format
        from google.protobuf.message import DecodeError

        schema, payload, string_list_fields = read_envelope(data)
        message_class, descriptor_bytes, schema_hash = self.compile(schema)
        message = message_class()
        row_type = message.DESCRIPTOR.fields_by_name["items"].message_type
        for name in string_list_fields:
            field = row_type.fields_by_name.get(name)
            nested = field.message_type if field is not None else None
            if (
                nested is None
                or len(nested.fields) != 1
                or nested.fields[0].name != "items"
                or not nested.fields[0].is_repeated
                or nested.fields[0].type != nested.fields[0].TYPE_BYTES
            ):
                raise FormatError(f"StringList hint does not match embedded schema: {name}")
        try:
            consumed = message.ParseFromString(payload)
        except DecodeError as exc:
            raise FormatError(f"Invalid TableData protobuf payload: {exc}") from exc
        if consumed != len(payload) or not message.IsInitialized():
            raise FormatError("Incomplete TableData protobuf message")
        standard = json_format.MessageToDict(message, preserving_proto_field_name=True)
        # A standards-compliant JSON roundtrip also rejects silent loss of unknown
        # protobuf fields, enum values or scalar precision before writing the export.
        restored = message_class()
        # Both alphabets are allowed by ProtoJSON. Use URL-safe input for the
        # Python protobuf parser, whose decoder is strict on Python 3.15+.
        roundtrip = transform_bytes(
            message, standard, lambda b: base64.urlsafe_b64encode(b).decode("ascii")
        )
        json_format.ParseDict(roundtrip, restored)
        if restored.SerializeToString(deterministic=True) != message.SerializeToString(
            deterministic=True
        ):
            raise FormatError("Protobuf JSON roundtrip loses fields or scalar precision")
        result = transform_bytes(message, standard) if self.bytes_mode == "utf8" else standard
        return {
            "rows": result.get("items", []),
            "schema": schema,
            "descriptor": descriptor_bytes,
            "message_type": message.DESCRIPTOR.full_name,
            "schema_sha256": schema_hash,
            "basetypes": string_list_fields,
            "payload_sha256": hashlib.sha256(payload).hexdigest(),
            "payload_bytes": len(payload),
            "row_count": len(message.items),
            "json_roundtrip_verified": True,
        }
