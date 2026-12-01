import math
import struct

from .evaluator import Record, Value
from .lexer import SQLError

FIXED_SIZES = (0, 1, 2, 3, 4, 6, 8, 8, 0, 0)


def malformed() -> SQLError: return SQLError("database disk image is malformed")


def encode_varint(number: int) -> bytes:
    if (number := number & (1 << 64) - 1) >= 1 << 56:
        return bytes(0x80 | number >> shift & 0x7f for shift in range(57, 7, -7)) + bytes((number & 0xff,))
    shifts = range(7 * ((max(number.bit_length(), 1) - 1) // 7), 0, -7)
    return bytes(0x80 | number >> shift & 0x7f for shift in shifts) + bytes((number & 0x7f,))


def read_varint(data: bytes, offset: int) -> tuple[int, int]:
    number = 0
    for index, byte in enumerate(data[offset:offset + 9]):
        if index == 8: return number << 8 | byte, offset + 9
        number = number << 7 | byte & 0x7f
        if byte < 0x80: return number, offset + index + 1
    raise malformed()


def signed(number: int) -> int: return number - (1 << 64) if number >= 1 << 63 else number


def encode_text(text: str) -> bytes:
    try: return text.encode(errors="surrogateescape")
    except UnicodeEncodeError: return text.encode(errors="surrogatepass")


def decode_text(data: bytes) -> str:
    try: return data.decode(errors="surrogatepass")
    except UnicodeDecodeError: return data.decode(errors="surrogateescape")


def encode_value(value: Value) -> tuple[int, bytes]:
    if value is None: return 0, b""
    if isinstance(value, float): return 7, struct.pack(">d", value)
    if isinstance(value, bytes): return 12 + 2 * len(value), value
    if isinstance(value, str): return 13 + 2 * len(text := encode_text(value)), text
    if value in (0, 1): return 8 + value, b""
    for serial, size in enumerate(FIXED_SIZES[1:7], 1):
        if -(limit := 1 << size * 8 - 1) <= value < limit: return serial, value.to_bytes(size, signed=True)
    raise OverflowError(value)


def value_size(serial: int) -> int:
    if serial >= 12: return (serial - 12) // 2
    if serial >= len(FIXED_SIZES): raise malformed()
    return FIXED_SIZES[serial]


def decode_value(serial: int, data: bytes) -> Value:
    if serial == 0: return None
    if serial < 7: return int.from_bytes(data, signed=True)
    if serial == 7: return None if math.isnan(number := float(struct.unpack(">d", data)[0])) else number
    if serial < 10: return serial - 8
    return data if serial % 2 == 0 else decode_text(data)


def encode_record(values: Record) -> bytes:
    encoded = [encode_value(value) for value in values]
    types = b"".join(encode_varint(serial) for serial, _ in encoded)
    size = len(types) + 1
    while size != (needed := len(types) + len(encode_varint(size))): size = needed
    return encode_varint(size) + types + b"".join(data for _, data in encoded)


def decode_record(data: bytes) -> Record:
    size, offset = read_varint(data, 0)
    if size > len(data): raise malformed()
    values: list[Value] = []
    start = size
    while offset < size:
        serial, offset = read_varint(data, offset)
        if (end := start + value_size(serial)) > len(data): raise malformed()
        values.append(decode_value(serial, data[start:end])); start = end
    if offset != size or start != len(data): raise malformed()
    return tuple(values)
