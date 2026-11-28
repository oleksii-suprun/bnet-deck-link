"""Read installation records from Battle.net Agent metadata."""


def message(data: bytes) -> dict[int, list[int | bytes]]:
    """Decode protobuf wire fields without a runtime dependency."""
    position = 0

    def varint() -> int:
        nonlocal position
        value = 0
        for shift in range(0, 70, 7):
            if position >= len(data):
                raise ValueError("Truncated product database")
            byte = data[position]
            position += 1
            if shift == 63 and byte > 1:
                raise ValueError("Database integer exceeds 64 bits")
            value |= (byte & 127) << shift
            if byte < 128:
                return value
        raise ValueError("Invalid database integer")

    fields: dict[int, list[int | bytes]] = {}
    while position < len(data):
        tag = varint()
        number, wire = tag >> 3, tag & 7
        if not number:
            raise ValueError("Invalid database field")
        if wire == 0:
            value: int | bytes = varint()
        else:
            if wire not in (1, 2, 5):
                raise ValueError(f"Unsupported database wire type {wire}")
            size = varint() if wire == 2 else 8 if wire == 1 else 4
            if size > len(data) - position:
                raise ValueError("Truncated database field")
            value = data[position : position + size]
            position += size
        fields.setdefault(number, []).append(value)
    return fields


def binary_field(record: dict[int, list[int | bytes]], number: int) -> bytes:
    value = record.get(number, [b""])[0]
    if not isinstance(value, bytes):
        raise ValueError(f"Database field {number} must contain bytes")
    return value


def installations(data: bytes) -> list[tuple[str, str, str]]:
    """Installed products as (uid, product code, Windows install path)."""
    result = []
    for entry in message(data).get(1, []):
        if not isinstance(entry, bytes):
            raise ValueError("Product installation must be a message")
        record = message(entry)
        uid = binary_field(record, 1).decode("utf-8")
        code = binary_field(record, 2).decode("utf-8")
        settings = message(binary_field(record, 3))
        path = binary_field(settings, 1).decode("utf-8")
        cached = message(binary_field(record, 4))
        state = message(binary_field(cached, 1))
        if code in {"agent", "bna"} or uid in {"agent", "bna"}:
            continue
        if path and uid and (state.get(1, [0])[0] == 1 or state.get(2, [0])[0] == 1):
            result.append((uid, code or uid, path))
    return result
