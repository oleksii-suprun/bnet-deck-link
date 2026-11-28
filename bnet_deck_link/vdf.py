"""Binary Steam shortcut codec."""

import struct
from io import BytesIO
from typing import Any, TypeAlias

Field: TypeAlias = tuple[int, bytes, "bytes | list[Field]"]


def decode(data: bytes) -> list[Field]:
    stream = BytesIO(data)

    def take(size: int) -> bytes:
        value = stream.read(size)
        if len(value) != size:
            raise ValueError("Truncated VDF")
        return value

    def string() -> bytes:
        value = bytearray()
        while True:
            char = take(1)
            if char == b"\0":
                return bytes(value)
            value.extend(char)

    result: list[Field] = []
    stack = [result]
    sizes = {2: 4, 3: 4, 4: 4, 6: 4, 7: 8}
    while stack:
        kind = take(1)[0]
        if kind == 8:
            stack.pop()
            continue
        key = string()
        if kind == 0:
            children: list[Field] = []
            stack[-1].append((kind, key, children))
            stack.append(children)
            if len(stack) > 64:
                raise ValueError("VDF nesting limit exceeded")
        elif kind == 1:
            stack[-1].append((kind, key, string()))
        elif kind in sizes:
            stack[-1].append((kind, key, take(sizes[kind])))
        else:
            raise ValueError(f"Unsupported VDF type: {kind}")
    if stream.read(1):
        raise ValueError("Trailing VDF data")
    return result


def encode(items: list[Field]) -> bytes:
    stream = BytesIO()
    pending = [iter(items)]
    while pending:
        field = next(pending[-1], None)
        if field is None:
            stream.write(b"\x08")
            pending.pop()
            continue
        kind, key, value = field
        if b"\0" in key:
            raise ValueError("VDF key contains a null byte")
        stream.write(bytes([kind]) + key + b"\0")
        if kind == 0:
            if not isinstance(value, list):
                raise ValueError("VDF object requires child fields")
            pending.append(iter(value))
        else:
            if not isinstance(value, bytes):
                raise ValueError("VDF scalar requires bytes")
            if kind == 1:
                if b"\0" in value:
                    raise ValueError("VDF string contains a null byte")
            elif kind not in {2, 3, 4, 6, 7} or len(value) != (8 if kind == 7 else 4):
                raise ValueError("Invalid VDF scalar type or length")
            stream.write(value)
            if kind == 1:
                stream.write(b"\0")
    return stream.getvalue()


def fields(items: bytes | list[Field]) -> dict[str, Any]:
    if not isinstance(items, list):
        raise ValueError("Expected a VDF object")
    result: dict[str, Any] = {}
    for kind, key, value in items:
        if isinstance(value, bytes) and kind == 1:
            result[key.decode().lower()] = value.decode(errors="surrogateescape")
        elif isinstance(value, bytes) and kind == 2:
            result[key.decode().lower()] = struct.unpack("<I", value)[0]
        else:
            result[key.decode().lower()] = value
    return result


def shortcut_entries(tree: list[Field]) -> list[Field]:
    objects = [value for kind, key, value in tree if kind == 0 and key == b"shortcuts"]
    if len(objects) != 1 or not isinstance(objects[0], list):
        raise ValueError("Expected one shortcuts object in shortcuts.vdf")
    entries = objects[0]
    if any(kind != 0 or not isinstance(value, list) for kind, _, value in entries):
        raise ValueError("Invalid shortcut entry")
    return entries
