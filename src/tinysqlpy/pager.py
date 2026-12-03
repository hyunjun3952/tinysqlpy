import os
import struct
import sys
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import suppress
from io import FileIO
from typing import IO

from .errors import SQLError, malformed

MAGIC = b"SQLite format 3\x00"
JOURNAL_MAGIC = bytes.fromhex("d9d505f920a163d7")
PAGE_SIZE = 4096
SECTOR_SIZE = 512
PENDING_BYTE = 1 << 30
LOCK_BYTE = 1 << 40
CACHE_PAGES = 2000
FREE_HEAD, FREE_COUNT, SCHEMA_COOKIE = 32, 36, 40

type Parsed = tuple[bool, tuple[tuple[int, bytes], ...], bytes]


def power_of_two(number: int, low: int, high: int) -> bool: return low <= number <= high and not number & number - 1


def sync(file: IO[bytes]) -> None: file.flush(); os.fsync(file.fileno())


def sync_directory(path: str) -> None:
    if os.name != "posix": return
    descriptor = os.open(os.path.dirname(os.path.abspath(path)), os.O_RDONLY)
    try: os.fsync(descriptor)
    finally: os.close(descriptor)


def checksum(nonce: int, page: bytes) -> int: return nonce + sum(page[len(page) - 200:0:-200]) & 0xffffffff


def write_journal(path: str, pages: list[tuple[int, bytes]], size: int, page_size: int) -> None:
    nonce = int.from_bytes(os.urandom(4))
    with open(path, "wb") as file:
        fields = struct.pack(">5I", len(pages), nonce, size, SECTOR_SIZE, page_size)
        file.write((bytes(len(JOURNAL_MAGIC)) + fields).ljust(SECTOR_SIZE, b"\x00"))
        for number, page in pages: file.write(struct.pack(">I", number) + page + struct.pack(">I", checksum(nonce, page)))
        sync(file)
        file.seek(0); file.write(JOURNAL_MAGIC); sync(file)
    sync_directory(path)


def journal_pages(journal: bytes, sector: int, page_size: int) -> Iterator[tuple[int, bytes]]:
    start, length = 0, page_size + 8
    while journal.startswith(JOURNAL_MAGIC, start) and start + 28 <= len(journal):
        count, nonce = struct.unpack_from(">II", journal, start + 8)
        offset = start + sector
        if count == 0xffffffff: count = (len(journal) - offset) // length
        for _ in range(count):
            if offset + length > len(journal): return
            number, page = int.from_bytes(journal[offset:offset + 4]), journal[offset + 4:offset + 4 + page_size]
            if not number or checksum(nonce, page) != int.from_bytes(journal[offset + 4 + page_size:offset + length]): return
            yield number, page
            offset += length
        start = (offset + sector - 1) // sector * sector


def replay(journal: bytes, file: IO[bytes]) -> None:
    if len(journal) < 28: return
    if journal.endswith(JOURNAL_MAGIC): raise SQLError("super-journals are not supported")
    size, sector, page_size = struct.unpack_from(">3I", journal, 16)
    if not (power_of_two(sector, 32, 65536) and power_of_two(page_size, 512, 65536)): raise malformed()
    for number, page in journal_pages(journal, sector, page_size):
        if number <= size: file.seek((number - 1) * page_size); file.write(page)
    file.truncate(size * page_size); sync(file)


def hot_journal(path: str) -> bool:
    try:
        with open(path, "rb") as file: return file.read(len(JOURNAL_MAGIC)) == JOURNAL_MAGIC
    except FileNotFoundError: return False


def discard_journal(path: str) -> None:
    try: os.remove(path)
    except PermissionError:
        with open(path, "r+b") as file: file.truncate(0); sync(file)
        return
    sync_directory(path)


def recover(path: str, file: IO[bytes]) -> None:
    if not hot_journal(path): return
    with open(path, "rb") as source: journal = source.read()
    if file.seek(0, os.SEEK_END): replay(journal, file)
    discard_journal(path)


def read_only() -> SQLError: return SQLError("attempt to write a readonly database")


def new_header(page_size: int) -> bytes:
    header = bytearray(page_size)
    struct.pack_into(">16sH6B", header, 0, MAGIC, page_size % 65535, 1, 1, 0, 64, 32, 32)
    return bytes(header)


def open_file(path: str, create: bool) -> IO[bytes]:
    try:
        try: return open(path, "r+b")
        except PermissionError: return open(path, "rb")
        except FileNotFoundError:
            if not create: raise
            return open(path, "x+b")
    except OSError as error: raise SQLError("unable to open database file") from error


def lock(file: IO[bytes]) -> None:
    descriptor = file.fileno()
    try:
        if sys.platform != "win32":
            import fcntl
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB); return
        import msvcrt
        os.lseek(descriptor, LOCK_BYTE, os.SEEK_SET)
        try: msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)  # pyrefly: ignore[missing-attribute]
        finally: os.lseek(descriptor, 0, os.SEEK_SET)
    except OSError as error: raise SQLError("database is locked") from error


class Pager:
    def __init__(self, path: str | None = None) -> None:
        self.path = None if path is None else os.path.realpath(path)
        self.file: IO[bytes] | None = None
        self.watch: FileIO | None = None
        self.identity: os.stat_result | None = None
        self.create = True
        self.page_size = self.usable = PAGE_SIZE
        self.size = self.committed = 0
        self.counter = b""
        self.cache: OrderedDict[int, bytes] = OrderedDict()
        self.parsed: OrderedDict[tuple[bytes, int, int], Parsed] = OrderedDict()
        self.dirty: dict[int, bytes] = {}
        self.undo: dict[int, bytes | None] = {}
        self.mark = 0

    def open(self) -> None:
        if self.path is None: return
        self.close(); self.file = open_file(self.path, self.create)
        self.create = False
        self.cache.clear()
        self.page_size = self.usable = PAGE_SIZE
        self.size = self.committed = 0
        self.counter = b""
        try:
            lock(self.file)
            self.watch = FileIO(self.path)
            self.identity = os.fstat(self.watch.fileno())
            journal = f"{self.path}-journal"
            if self.file.writable(): recover(journal, self.file)
            elif hot_journal(journal): raise read_only()
            if not (length := self.file.seek(0, os.SEEK_END)): return
            self.file.seek(0)
            self.read_header(self.file.read(100), length)
        except (SQLError, OSError): self.close(); raise

    def read_header(self, header: bytes, length: int) -> None:
        if len(header) < 100 or not header.startswith(MAGIC): raise SQLError("file is not a database")
        page_size, write_version, read_version, reserved, *fractions = struct.unpack_from(">H6B", header, 16)
        if page_size == 1: page_size = 65536
        if not power_of_two(page_size, 512, 65536) or fractions != [64, 32, 32]: raise SQLError("file is not a database")
        if page_size - reserved < 480: raise SQLError("file is not a database")
        counter, size = struct.unpack_from(">II", header, 24)
        schema_format, _, largest_root, encoding = struct.unpack_from(">4I", header, 44)
        if (write_version, read_version) != (1, 1): raise SQLError("unsupported file format: WAL mode")
        if schema_format not in (0, 4): raise SQLError("unsupported file format")
        if largest_root: raise SQLError("unsupported file format: auto-vacuum")
        if encoding not in (0, 1): raise SQLError("unsupported file format: only UTF-8 is supported")
        if not size or counter != struct.unpack_from(">I", header, 92)[0]: size = length // page_size
        if size > length // page_size: raise malformed()
        self.page_size, self.usable = page_size, page_size - reserved
        self.size = self.committed = size
        self.counter = header[24:28]

    def modified(self) -> bool:
        if self.path is None or self.watch is None or self.identity is None: return False
        same_file = os.path.samestat(os.stat(self.path), self.identity)
        self.watch.seek(24)
        if same_file and self.watch.read(4) == self.counter: return False
        if hot_journal(f"{self.path}-journal"): raise SQLError("database is locked")
        return True

    def close(self) -> None:
        for file in (self.watch, self.file):
            if file is None: continue
            with suppress(OSError): file.close()

    def read(self, number: int) -> bytes:
        if not 1 <= number <= self.size: raise malformed()
        if (page := self.dirty.get(number) or self.cache.get(number)) is not None: return page
        if self.file is None: raise malformed()
        self.file.seek((number - 1) * self.page_size)
        if len(page := self.file.read(self.page_size)) != self.page_size: raise malformed()
        self.cache[number] = page
        self.trim()
        return page

    def trim(self) -> None:
        if self.file is None: return
        while len(self.cache) > CACHE_PAGES: self.cache.popitem(last=False)

    def write(self, number: int, page: bytes) -> None:
        if page != self.read(number): self.put(number, page)

    def put(self, number: int, page: bytes) -> None:
        if self.file is not None and not self.file.writable(): raise read_only()
        self.undo.setdefault(number, self.dirty.get(number))
        self.dirty[number] = page

    def header(self, offset: int) -> int: return int.from_bytes(self.read(1)[offset:offset + 4])

    def set_header(self, offset: int, value: int) -> None:
        page = bytearray(self.read(1))
        struct.pack_into(">I", page, offset, value & 0xffffffff)
        self.write(1, bytes(page))

    def append(self) -> int:
        self.size += 1
        if self.size == PENDING_BYTE // self.page_size + 1:
            self.put(self.size, bytes(self.page_size)); self.size += 1
        self.put(self.size, new_header(self.page_size) if self.size == 1 else bytes(self.page_size))
        return self.size

    def trunk(self, number: int) -> tuple[int, int, bytearray]:
        page = bytearray(self.read(number))
        following, count = struct.unpack_from(">II", page)
        if count > self.usable // 4 - 2: raise malformed()
        return following, count, page

    def pop_free(self, head: int) -> int:
        following, count, page = self.trunk(head)
        if not count: self.set_header(FREE_HEAD, following); return head
        struct.pack_into(">I", page, 4, count - 1); self.write(head, bytes(page))
        return int.from_bytes(page[4 + count * 4:8 + count * 4])

    def add_leaf(self, head: int, number: int) -> bool:
        _, count, page = self.trunk(head)
        if count >= self.usable // 4 - 8: return False
        struct.pack_into(">I", page, 8 + count * 4, number)
        struct.pack_into(">I", page, 4, count + 1)
        self.write(head, bytes(page))
        return True

    def allocate(self) -> int:
        if not self.size or not (head := self.header(FREE_HEAD)): return self.append()
        if not 2 <= (number := self.pop_free(head)) <= self.size: raise malformed()
        self.set_header(FREE_COUNT, self.header(FREE_COUNT) - 1)
        self.put(number, bytes(self.page_size))
        return number

    def free(self, number: int) -> None:
        if not 2 <= number <= self.size: raise malformed()
        self.set_header(FREE_COUNT, self.header(FREE_COUNT) + 1)
        head = self.header(FREE_HEAD)
        if head and self.add_leaf(head, number): return
        self.write(number, struct.pack(">II", head, 0).ljust(self.page_size, b"\x00"))
        self.set_header(FREE_HEAD, number)

    def stamp(self) -> None:
        counter, page = self.header(24) + 1, bytearray(self.read(1))
        for offset, value in ((24, counter), (28, self.size), (44, 4), (56, 1), (92, counter), (96, 3_045_000)):
            struct.pack_into(">I", page, offset, value & 0xffffffff)
        self.write(1, bytes(page))

    def commit(self) -> None:
        if not self.dirty: return
        self.stamp()
        if self.file is not None: self.save(self.file)
        self.cache.update(self.dirty)
        self.committed, self.counter = self.size, self.cache[1][24:28]
        self.dirty.clear()
        self.trim()

    def original(self, file: IO[bytes], number: int) -> tuple[int, bytes]:
        file.seek((number - 1) * self.page_size)
        if len(page := file.read(self.page_size)) != self.page_size: raise malformed()
        return number, page

    def save(self, file: IO[bytes]) -> None:
        journal = f"{self.path}-journal"
        originals = [self.original(file, number) for number in sorted(self.dirty) if number <= self.committed]
        write_journal(journal, originals, self.committed, self.page_size)
        for number, page in sorted(self.dirty.items()):
            file.seek((number - 1) * self.page_size); file.write(page)
        sync(file)
        discard_journal(journal)

    def start_statement(self) -> None: self.undo.clear(); self.mark = self.size

    def undo_statement(self) -> bool:
        for number, page in self.undo.items():
            if page is None: self.dirty.pop(number, None); continue
            self.dirty[number] = page
        self.size = self.mark
        return bool(self.undo)

    def rollback(self) -> bool:
        changed = bool(self.dirty)
        self.dirty.clear(); self.size = self.committed
        return changed
