"""Reader for the Kiwi wire format used inside `.fig` files.

The format is defined by `evanw/kiwi` (`js/bb.ts`, `js/binary.ts`, `js/js.ts`).
It has two layers:

* a self-describing **schema** (chunk 0) listing every enum, struct and message
  with the numeric ids and types of their fields;
* a **message** (chunk 1) encoded against that schema.

Messages are tag based and end at tag `0`; structs are positional and have no
tags. Field ids and enum values are version specific, so everything is resolved
by name through the embedded schema rather than hardcoded.

Details that matter for byte fidelity:

* strings are null terminated UTF-8, not length prefixed;
* a zero float is stored as a single `0x00` byte, otherwise four bytes with the
  exponent rotated by nine bits;
* in 64-bit varints the ninth byte is taken whole instead of masked to 7 bits.
"""

from __future__ import annotations

import struct

KINDS = ("ENUM", "STRUCT", "MESSAGE")
PRIMITIVES = ("bool", "byte", "int", "uint", "float", "string", "int64", "uint64")

ENUM, STRUCT, MESSAGE = 0, 1, 2


class ByteBuffer:
    """Sequential reader over an immutable bytes object."""

    __slots__ = ("data", "_index")

    def __init__(self, data: bytes) -> None:
        self.data = data
        self._index = 0

    @property
    def offset(self) -> int:
        return self._index

    @property
    def remaining(self) -> int:
        return len(self.data) - self._index

    def _need(self, count: int) -> int:
        index = self._index
        if index + count > len(self.data):
            raise ValueError(f"read past end of buffer at offset {index}")
        self._index = index + count
        return index

    def byte(self) -> int:
        return self.data[self._need(1)]

    def varuint(self) -> int:
        value = 0
        shift = 0
        while True:
            byte = self.byte()
            value |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80 or shift >= 35:
                return value

    def varint(self) -> int:
        value = self.varuint()
        return ~(value >> 1) if value & 1 else value >> 1

    def varuint64(self) -> int:
        value = 0
        shift = 0
        while True:
            byte = self.byte()
            if not byte & 0x80 or shift >= 56:
                break
            value |= (byte & 0x7F) << shift
            shift += 7
        return value | (byte << shift)

    def varint64(self) -> int:
        value = self.varuint64()
        return ~(value >> 1) if value & 1 else value >> 1

    def varfloat(self) -> float:
        if self.byte() == 0:
            return 0.0
        self._index -= 1

        start = self._need(4)
        bits = int.from_bytes(self.data[start:start + 4], "little")
        bits = ((bits << 23) | (bits >> 9)) & 0xFFFF_FFFF
        return struct.unpack("<f", struct.pack("<I", bits))[0]

    def string(self) -> str:
        chars: list[str] = []
        while True:
            a = self.byte()
            if a < 0xC0:
                code_point = a
            else:
                b = self.byte()
                if a < 0xE0:
                    code_point = ((a & 0x1F) << 6) | (b & 0x3F)
                else:
                    c = self.byte()
                    if a < 0xF0:
                        code_point = ((a & 0x0F) << 12) | ((b & 0x3F) << 6) | (c & 0x3F)
                    else:
                        d = self.byte()
                        code_point = (
                            ((a & 0x07) << 18)
                            | ((b & 0x3F) << 12)
                            | ((c & 0x3F) << 6)
                            | (d & 0x3F)
                        )

            if code_point == 0:
                break
            chars.append(chr(code_point) if code_point <= 0x10FFFF else "\ufffd")

        return "".join(chars)

    def byte_array(self) -> bytes:
        start = self._need(self.varuint())
        return self.data[start:self._index]


class Field:
    __slots__ = ("name", "type", "is_array", "value")

    def __init__(self, name: str, type_: str | int | None, is_array: bool, value: int) -> None:
        self.name = name
        self.type = type_
        self.is_array = is_array
        self.value = value

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "type": self.type,
            "isArray": self.is_array,
            "value": self.value,
        }


class Definition:
    __slots__ = ("name", "kind", "fields", "fields_by_id", "values_by_name", "names_by_value")

    def __init__(self, name: str, kind: str, fields: list[Field]) -> None:
        self.name = name
        self.kind = kind
        self.fields = fields
        self.fields_by_id = {field.value: field for field in fields}
        self.values_by_name = {field.name: field.value for field in fields}
        self.names_by_value = {field.value: field.name for field in fields}

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "kind": self.kind,
            "fields": [field.as_dict() for field in self.fields],
        }


class Schema:
    def __init__(self, definitions: list[Definition]) -> None:
        self.definitions = definitions
        self.by_name = {definition.name: definition for definition in definitions}

    def __len__(self) -> int:
        return len(self.definitions)

    def counts(self) -> dict[str, int]:
        result = {kind: 0 for kind in KINDS}
        for definition in self.definitions:
            result[definition.kind] += 1
        return result

    def definition(self, name: str) -> Definition:
        try:
            return self.by_name[name]
        except KeyError:
            raise ValueError(f"schema has no definition named {name!r}") from None


def decode_binary_schema(buffer: bytes | ByteBuffer) -> Schema:
    bb = buffer if isinstance(buffer, ByteBuffer) else ByteBuffer(buffer)
    definition_count = bb.varuint()
    raw: list[tuple[str, str, list[Field]]] = []

    for _ in range(definition_count):
        name = bb.string()
        kind = KINDS[bb.byte()]
        field_count = bb.varuint()
        fields = [
            Field(bb.string(), bb.varint(), bool(bb.byte() & 1), bb.varuint())
            for _ in range(field_count)
        ]
        raw.append((name, kind, fields))

    # Type ids may point forward, so they are resolved only once every
    # definition is known.
    definitions = [Definition(name, kind, fields) for name, kind, fields in raw]
    for definition in definitions:
        for field in definition.fields:
            type_id = field.type
            if definition.kind == "ENUM":
                field.type = None
            elif isinstance(type_id, int):
                if type_id < 0:
                    index = ~type_id
                    if index >= len(PRIMITIVES):
                        raise ValueError(f"invalid primitive type {type_id}")
                    field.type = PRIMITIVES[index]
                else:
                    if type_id >= len(definitions):
                        raise ValueError(f"invalid definition reference {type_id}")
                    field.type = definitions[type_id].name

    return Schema(definitions)


class Decoder:
    """Decodes messages against a schema."""

    def __init__(self, schema: Schema) -> None:
        self.schema = schema
        self.buffer: ByteBuffer | None = None

    def decode(self, data: bytes, name: str = "Message") -> dict:
        self.buffer = ByteBuffer(data)
        return self._read(self.buffer, self.schema.definition(name))

    @property
    def unconsumed(self) -> int:
        return self.buffer.remaining if self.buffer else 0

    def _read(self, bb: ByteBuffer, definition: Definition) -> dict:
        result: dict = {}
        if definition.kind == "MESSAGE":
            while True:
                tag = bb.varuint()
                if tag == 0:
                    return result
                field = definition.fields_by_id.get(tag)
                if field is None:
                    raise ValueError(
                        f"{definition.name}: unknown field id {tag} at offset {bb.offset}"
                    )
                result[field.name] = self._read_field(bb, field)
        else:
            for field in definition.fields:
                result[field.name] = self._read_field(bb, field)
            return result

    def _read_field(self, bb: ByteBuffer, field: Field):
        if field.is_array:
            if field.type == "byte":
                return bb.byte_array()
            return [self._read_type(bb, field.type) for _ in range(bb.varuint())]
        return self._read_type(bb, field.type)

    def _read_type(self, bb: ByteBuffer, type_name: str | None):
        if type_name == "bool":
            return bb.byte() > 0
        if type_name == "byte":
            return bb.byte()
        if type_name == "int":
            return bb.varint()
        if type_name == "uint":
            return bb.varuint()
        if type_name == "float":
            return bb.varfloat()
        if type_name == "string":
            return bb.string()
        if type_name == "int64":
            return bb.varint64()
        if type_name == "uint64":
            return bb.varuint64()

        definition = self.schema.definition(type_name)
        if definition.kind == "ENUM":
            value = bb.varuint()
            return definition.names_by_value.get(value, value)
        return self._read(bb, definition)
