import struct
from bisect import bisect_left
from collections.abc import Generator, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from functools import total_ordering
from itertools import accumulate
from operator import sub
from typing import Any

from .btree import MAX_DEPTH, visit
from .errors import SQLError, malformed
from .evaluator import collate, sort_key
from .pager import Pager
from .record import decode_record, encode_record, encode_varint, read_varint
from .values import Record

INTERIOR, LEAF = 2, 10
KEY_CACHE = 100_000
PAGE_CACHE = 512

type Key = tuple[Any, ...]
type Path = list[tuple[int, int]]


@total_ordering
class Descending:
    def __init__(self, key: Any) -> None: self.key = key

    def __eq__(self, other: object) -> bool: return isinstance(other, Descending) and self.key == other.key

    def __lt__(self, other: "Descending") -> bool: return other.key < self.key

    def __hash__(self) -> int: return hash(self.key)


class Order:
    def __init__(self, collations: Sequence[str], descending: Sequence[bool]) -> None:
        self.collations, self.descending = tuple(collations), tuple(descending)

    def part(self, position: int, value: Any) -> Any:
        if position >= len(self.collations): return sort_key(value)
        key = sort_key(collate(value, self.collations[position]))
        return Descending(key) if self.descending[position] else key

    def key(self, values: Record) -> tuple[Any, ...]:
        return tuple(self.part(position, value) for position, value in enumerate(values))


@dataclass
class Node:
    cells: list[bytes]
    children: list[int]
    size: int | None = None

    def cost(self, cell: bytes) -> int: return len(cell) + (6 if self.children else 2)

    def adjust(self, delta: int) -> None:
        if self.size is not None: self.size += delta

    def add(self, index: int, cell: bytes) -> None:
        self.cells.insert(index, cell)
        self.adjust(self.cost(cell))

    def pop(self, index: int = -1) -> bytes:
        self.adjust(-self.cost(cell := self.cells.pop(index)))
        return cell

    def replace(self, index: int, cell: bytes) -> None:
        self.adjust(len(cell) - len(self.cells[index]))
        self.cells[index] = cell


def used(node: Node) -> int:
    if node.size is None: node.size = (12 if node.children else 8) + sum(map(node.cost, node.cells))
    return node.size


class IndexTree:
    def __init__(self, pager: Pager, root: int, order: Order) -> None:
        self.pager, self.root, self.order = pager, root, order
        self.nodes: dict[int, Node] = {}
        self.dirty: set[int] = set()
        self.keys: dict[bytes, Key] = {}
        self.parsed: dict[bytes, Node] = {}

    @classmethod
    def create(cls, pager: Pager, order: Order) -> "IndexTree":
        tree = cls(pager, pager.allocate(), order)
        tree.store(tree.root, Node([], []))
        return tree

    def scan(self) -> Iterator[bytes]:
        for cell in self.walk(self.root, 0, set(), None): yield self.payload(cell)

    def seek(self, prefix: Record) -> Iterator[bytes]:
        target = self.order.key(prefix)
        for cell in self.walk(self.root, 0, set(), target):
            if self.key(cell)[:len(target)] != target: return
            yield self.payload(cell)

    def span(self, prefix: Record, low: tuple[Any, bool] | None, high: tuple[Any, bool] | None) -> Iterator[bytes]:
        head = self.order.key(prefix)
        start = self.order.key((*prefix, None if low is None else low[0]))
        stop, closed = (None, False) if high is None else (self.order.key((*prefix, high[0])), high[1])
        skip = low is None or not low[1]
        for cell in self.walk(self.root, 0, set(), start):
            key = self.key(cell)
            if key[:len(head)] != head: return
            if stop is not None and ((above := key[:len(stop)]) > stop or (above == stop and not closed)): return
            if skip and key[:len(start)] == start: continue
            yield self.payload(cell)

    def walk(self, number: int, depth: int, seen: set[int], low: Key | None) -> Iterator[bytes]:
        node = self.load(visit(number, seen), depth)
        start = 0 if low is None else bisect_left(node.cells, low, key=self.key)
        for position in range(start, len(node.cells) + 1):
            if node.children: yield from self.walk(node.children[position], depth + 1, seen, low if position == start else None)
            if position < len(node.cells): yield node.cells[position]

    def destroy(self) -> None:
        pages: set[int] = set()
        self.collect(self.root, 0, pages)
        for number in sorted(pages): self.pager.free(number)

    def collect(self, number: int, depth: int, pages: set[int]) -> None:
        node = self.load(visit(number, pages), depth)
        for cell in node.cells:
            for page, _ in self.overflow(cell): visit(page, pages)
        for child in node.children: self.collect(child, depth + 1, pages)

    def local_size(self, size: int) -> int:
        usable = self.pager.usable
        largest, smallest = (usable - 12) * 64 // 255 - 23, (usable - 12) * 32 // 255 - 23
        if size <= largest: return size
        local = smallest + (size - smallest) % (usable - 4)
        return local if local <= largest else smallest

    def overflow(self, cell: bytes) -> Iterator[tuple[int, bytes]]:
        size, _ = read_varint(cell, 0)
        if (remaining := size - self.local_size(size)) <= 0: return
        if size > self.pager.size * self.pager.page_size: raise malformed()
        number = int.from_bytes(cell[-4:])
        while remaining > 0:
            page = self.pager.read(number)
            yield number, (chunk := page[4:4 + min(remaining, self.pager.usable - 4)])
            remaining -= len(chunk); number = int.from_bytes(page[:4])

    def payload(self, cell: bytes) -> bytes:
        size, offset = read_varint(cell, 0)
        local = cell[offset:offset + self.local_size(size)]
        return local + b"".join(chunk for _, chunk in self.overflow(cell))

    def key(self, cell: bytes) -> Key:
        if (found := self.keys.get(cell)) is not None: return found
        key = self.order.key(decode_record(self.payload(cell)))
        size, _ = read_varint(cell, 0)
        if self.local_size(size) < size: return key
        if len(self.keys) >= KEY_CACHE: self.keys.clear()
        self.keys[cell] = key
        return key

    def make_cell(self, payload: bytes) -> bytes:
        local = self.local_size(len(payload))
        cell = encode_varint(len(payload)) + payload[:local]
        if local == len(payload): return cell
        following, step = 0, self.pager.usable - 4
        for start in reversed(range(local, len(payload), step)):
            number = self.pager.allocate()
            page = struct.pack(">I", following) + payload[start:start + step]
            self.pager.write(number, page.ljust(self.pager.page_size, b"\x00"))
            following = number
        return cell + struct.pack(">I", following)

    def parse_cell(self, page: bytes, offset: int) -> bytes:
        size, position = read_varint(page, offset)
        local = self.local_size(size)
        if (end := position + local + (4 if size > local else 0)) > self.pager.usable: raise malformed()
        return page[offset:end]

    def load(self, number: int, depth: int) -> Node:
        if depth > MAX_DEPTH: raise malformed()
        page = self.pager.read(number)
        if (node := self.parsed.get(page)) is None:
            if len(self.parsed) >= PAGE_CACHE: self.parsed.clear()
            node = self.parsed[page] = self.parse(page)
        return Node(list(node.cells), list(node.children))

    def parse(self, page: bytes) -> Node:
        usable = self.pager.usable
        if (kind := page[0]) not in (INTERIOR, LEAF): raise malformed()
        pointers = 8 if kind == LEAF else 12
        count = int.from_bytes(page[3:5])
        if (first := pointers + 2 * count) > usable: raise malformed()
        offsets = struct.unpack_from(f">{count}H", page, pointers)
        if not all(first <= offset < usable for offset in offsets): raise malformed()
        if kind == LEAF: return Node([self.parse_cell(page, offset) for offset in offsets], [])
        cells = [self.parse_cell(page, offset + 4) for offset in offsets]
        return Node(cells, [int.from_bytes(page[offset:offset + 4]) for offset in offsets] + [int.from_bytes(page[8:12])])

    def store(self, number: int, node: Node) -> None:
        usable = self.pager.usable
        parts = [child.to_bytes(4) + cell for child, cell in zip(node.children, node.cells, strict=False)] or node.cells
        bounds = list(accumulate(map(len, parts), sub, initial=usable))
        page = bytearray(self.pager.page_size)
        page[bounds[-1]:usable] = b"".join(reversed(parts))
        struct.pack_into(">BHHHB", page, 0, INTERIOR if node.children else LEAF, 0, len(parts), bounds[-1] % 65536, 0)
        if node.children: page[8:12] = struct.pack(">I", node.children[-1])
        struct.pack_into(f">{len(parts)}H", page, 12 if node.children else 8, *bounds[1:])
        self.pager.write(number, bytes(page))

    def apply(self, removed: Iterable[bytes], added: Iterable[bytes]) -> None:
        try:
            for payload in removed: self.remove(payload)
            for payload in added: self.insert(payload)
            for number in sorted(self.dirty): self.store(number, self.nodes[number])
        finally:
            self.nodes.clear(); self.dirty.clear()

    def fetch(self, number: int, depth: int) -> Node:
        if (node := self.nodes.get(number)) is None: node = self.nodes[number] = self.load(number, depth)
        return node

    def allocate(self, node: Node) -> int:
        self.nodes[number := self.pager.allocate()] = node
        self.dirty.add(number)
        return number

    def release(self, number: int) -> None:
        self.pager.free(number)
        self.nodes.pop(number, None); self.dirty.discard(number)

    def descend(self, key: Key, stop: bool) -> tuple[Path, bool]:
        path: Path = []
        number = self.root
        while True:
            if any(number == visited for visited, _ in path): raise malformed()
            node = self.fetch(number, len(path))
            index = bisect_left(node.cells, key, key=self.key)
            path.append((number, index))
            found = stop and index < len(node.cells) and self.key(node.cells[index]) == key
            if found or not node.children: return path, found
            number = node.children[index]

    def insert(self, payload: bytes) -> None:
        path, _ = self.descend(self.order.key(decode_record(payload)), False)
        number, index = path[-1]
        self.nodes[number].add(index, self.make_cell(payload))
        self.dirty.add(number)
        self.fix(path)

    def remove(self, payload: bytes) -> None:
        path, found = self.descend(self.order.key(decode_record(payload)), True)
        if not found: raise malformed()
        number, index = path[-1]
        node = self.nodes[number]
        for page, _ in list(self.overflow(node.cells[index])): self.pager.free(page)
        self.dirty.add(number)
        if not node.children:
            node.pop(index)
            self.fix(path)
            return
        child = node.children[index]
        while True:
            if any(child == visited for visited, _ in path): raise malformed()
            leaf = self.fetch(child, len(path))
            path.append((child, len(leaf.children) - 1))
            if not leaf.children: break
            child = leaf.children[-1]
        if not leaf.cells: raise malformed()
        node.replace(index, leaf.pop())
        self.dirty.add(child)
        self.fix(path)

    def fix(self, path: Path) -> None:
        for depth in range(len(path) - 1, 0, -1): self.balance(*path[depth - 1], depth)
        while used(root := self.nodes[self.root]) > self.pager.usable:
            self.nodes[self.root] = Node([], [self.allocate(root)])
            self.split_child(self.root, 0, 1)
        if root.children and not root.cells:
            self.nodes[self.root] = self.fetch(child := root.children[0], 1)
            self.release(child)
        self.dirty.add(self.root)

    def balance(self, number: int, index: int, depth: int) -> None:
        parent = self.nodes[number]
        size = used(self.fetch(parent.children[index], depth))
        if self.pager.usable // 4 <= size <= self.pager.usable: return
        if size > self.pager.usable or len(parent.children) == 1: self.split_child(number, index, depth); return
        first = index - 1 if index == len(parent.children) - 1 else index
        self.split_child(number, first, depth, 2)

    def split_child(self, number: int, first: int, depth: int, count: int = 1) -> None:
        parent = self.nodes[number]
        numbers = parent.children[first:first + count]
        if len(set(numbers)) != len(numbers): raise malformed()
        nodes = [self.fetch(child, depth) for child in numbers]
        if any(bool(node.children) != bool(nodes[0].children) for node in nodes): raise malformed()
        merged = Node([*nodes[0].cells], [*nodes[0].children])
        for separator, node in zip(parent.cells[first:first + count - 1], nodes[1:], strict=True):
            merged.cells += [separator, *node.cells]; merged.children += node.children
        parts, separators = self.split(merged)
        for child in numbers[len(parts):]: self.release(child)
        for child, part in zip(numbers, parts, strict=False): self.nodes[child] = part; self.dirty.add(child)
        pages = numbers[:len(parts)] + [self.allocate(part) for part in parts[len(numbers):]]
        parent.cells[first:first + count - 1] = separators
        parent.children[first:first + count] = pages
        parent.size = None
        self.dirty.add(number)

    def split(self, node: Node) -> tuple[list[Node], list[bytes]]:
        if used(node) <= self.pager.usable: return [node], []
        sizes = list(accumulate(len(cell) + (6 if node.children else 2) for cell in node.cells))
        middle = min(max(bisect_left(sizes, sizes[-1] // 2), 1), len(sizes) - 2)
        left, separators = self.split(Node(node.cells[:middle], node.children[:middle + 1]))
        right, others = self.split(Node(node.cells[middle + 1:], node.children[middle + 1:]))
        return [*left, *right], [*separators, node.cells[middle], *others]


class Index:
    def __init__(self, name: str, label: str, positions: tuple[int, ...], tree: IndexTree, unique: bool) -> None:
        self.name, self.label, self.positions, self.tree, self.unique = name, label, positions, tree, unique
        self.removed: list[bytes] = []
        self.added: list[bytes] = []
        self.gone: set[bytes] = set()
        self.taken: set[Key] = set()

    def key(self, values: Record) -> Record: return tuple(values[position] for position in self.positions)

    def payload(self, rowid: int, values: Record) -> bytes: return encode_record((*self.key(values), rowid))

    def check(self, values: Record) -> None:
        if not self.unique or None in (key := self.key(values)): return
        if self.tree.order.key(key) in self.taken or any(payload not in self.gone for payload in self.tree.seek(key)):
            raise SQLError(f"UNIQUE constraint failed: {self.label}")

    def add(self, rowid: int, values: Record) -> None:
        self.check(values)
        self.added.append(self.payload(rowid, values))
        if self.unique and None not in (key := self.key(values)): self.taken.add(self.tree.order.key(key))

    def remove(self, rows: Iterable[tuple[int, Record]]) -> None:
        for rowid, values in rows: self.drop(self.payload(rowid, values))

    def drop(self, payload: bytes) -> None:
        self.removed.append(payload)
        self.gone.add(payload)

    def replace(self, rowid: int, old: Record, new_rowid: int, new: Record) -> None:
        if (removed := self.payload(rowid, old)) == self.payload(new_rowid, new): return
        self.drop(removed)
        self.add(new_rowid, new)

    def flush(self) -> None: self.tree.apply(self.removed, self.added)

    def discard(self) -> None:
        self.removed.clear(); self.added.clear(); self.gone.clear(); self.taken.clear()


@contextmanager
def staged(indexes: Iterable[Index]) -> Generator[None]:
    indexes = list(indexes)
    try:
        yield
        for index in indexes: index.flush()
    finally:
        for index in indexes: index.discard()
