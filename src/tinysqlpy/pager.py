import os
import struct
from typing import IO

from .lexer import SQLError
from .record import malformed

MAGIC = b"SQLite format 3\x00"
PAGE_SIZE = 4096
PENDING_BYTE = 1 << 30
FREE_HEAD, FREE_COUNT, SCHEMA_COOKIE = 32, 36, 40


def new_header(page_size: int) -> bytes:
    header = bytearray(page_size)
    struct.pack_into(">16sH6B", header, 0, MAGIC, page_size % 65535, 1, 1, 0, 64, 32, 32)
    return bytes(header)


def open_file(path: str) -> IO[bytes]:
    try:
        try: return open(path, "r+b")
        except FileNotFoundError: return open(path, "x+b")
    except OSError as error: raise SQLError("unable to open database file") from error


class Pager:
    def __init__(self, path: str | None = None) -> None:
        self.path = path
        self.file: IO[bytes] | None = None
        self.page_size = self.usable = PAGE_SIZE
        self.size = self.committed = 0
        self.cache: dict[int, bytes] = {}
        self.dirty: dict[int, bytes] = {}

    def open(self) -> None:
        if self.path is None: return
        self.close(); self.file = open_file(self.path)
        self.cache.clear()
        self.page_size = self.usable = PAGE_SIZE
        length = self.file.seek(0, os.SEEK_END)
        self.size = self.committed = 0
        if not length: return
        self.file.seek(0)
        try: self.read_header(self.file.read(100), length)
        except SQLError: self.close(); raise

    def read_header(self, header: bytes, length: int) -> None:
        if len(header) < 100 or not header.startswith(MAGIC): raise SQLError("file is not a database")
        page_size, write_version, read_version, reserved, *fractions = struct.unpack_from(">H6B", header, 16)
        if page_size == 1: page_size = 65536
        if not 512 <= page_size <= 65536 or page_size & page_size - 1 or fractions != [64, 32, 32]:
            raise SQLError("file is not a database")
        if page_size - reserved < 480: raise SQLError("file is not a database")
        counter, size = struct.unpack_from(">II", header, 24)
        schema_format, _, largest_root, encoding = struct.unpack_from(">4I", header, 44)
        if (write_version, read_version) != (1, 1): raise SQLError("unsupported file format: WAL mode")
        if schema_format not in (0, 4): raise SQLError("unsupported file format")
        if largest_root: raise SQLError("unsupported file format: auto-vacuum")
        if encoding not in (0, 1): raise SQLError("unsupported file format: only UTF-8 is supported")
        if not size or counter != struct.unpack_from(">I", header, 92)[0]: size = length // page_size
        self.page_size, self.usable = page_size, page_size - reserved
        self.size = self.committed = size

    def close(self) -> None:
        if self.file is not None: self.file.close()

    def read(self, number: int) -> bytes:
        if not 1 <= number <= self.size: raise malformed()
        if (page := self.dirty.get(number) or self.cache.get(number)) is not None: return page
        if self.file is None: raise malformed()
        self.file.seek((number - 1) * self.page_size)
        if len(page := self.file.read(self.page_size)) != self.page_size: raise malformed()
        self.cache[number] = page
        return page

    def write(self, number: int, page: bytes) -> None:
        if page != self.read(number): self.dirty[number] = page

    def header(self, offset: int) -> int: return int.from_bytes(self.read(1)[offset:offset + 4])

    def set_header(self, offset: int, value: int) -> None:
        page = bytearray(self.read(1))
        struct.pack_into(">I", page, offset, value & 0xffffffff)
        self.write(1, bytes(page))

    def append(self) -> int:
        self.size += 1
        if self.size == PENDING_BYTE // self.page_size + 1:
            self.dirty[self.size] = bytes(self.page_size); self.size += 1
        self.dirty[self.size] = new_header(self.page_size) if self.size == 1 else bytes(self.page_size)
        return self.size

    def trunk(self, number: int) -> tuple[int, int, bytearray]:
        page = bytearray(self.read(number))
        following, count = struct.unpack_from(">II", page)
        if count > self.usable // 4 - 2: raise malformed()
        return following, count, page

    def allocate(self) -> int:
        if not self.size or not (head := self.header(FREE_HEAD)): return self.append()
        following, count, page = self.trunk(head)
        if count:
            number = int.from_bytes(page[4 + count * 4:8 + count * 4])
            struct.pack_into(">I", page, 4, count - 1); self.write(head, bytes(page))
        else:
            number = head; self.set_header(FREE_HEAD, following)
        if not 2 <= number <= self.size: raise malformed()
        self.set_header(FREE_COUNT, self.header(FREE_COUNT) - 1)
        self.dirty[number] = bytes(self.page_size)
        return number

    def free(self, number: int) -> None:
        if not 2 <= number <= self.size: raise malformed()
        self.set_header(FREE_COUNT, self.header(FREE_COUNT) + 1)
        if head := self.header(FREE_HEAD):
            _, count, page = self.trunk(head)
            if count < self.usable // 4 - 8:
                struct.pack_into(">I", page, 8 + count * 4, number)
                struct.pack_into(">I", page, 4, count + 1)
                self.write(head, bytes(page))
                return
        self.write(number, struct.pack(">II", head, 0).ljust(self.page_size, b"\x00"))
        self.set_header(FREE_HEAD, number)

    def stamp(self) -> None:
        counter = self.header(24) + 1
        for offset, value in ((24, counter), (28, self.size), (44, 4), (56, 1), (92, counter), (96, 3_045_000)):
            self.set_header(offset, value)

    def commit(self) -> None:
        if not self.dirty: return
        self.stamp()
        if self.file is not None: self.save(self.file)
        self.cache.update(self.dirty); self.dirty.clear()
        self.committed = self.size

    def save(self, file: IO[bytes]) -> None:
        for number, page in sorted(self.dirty.items()):
            file.seek((number - 1) * self.page_size); file.write(page)
        file.flush(); os.fsync(file.fileno())

    def rollback(self) -> bool:
        changed = bool(self.dirty)
        self.dirty.clear(); self.size = self.committed
        return changed
