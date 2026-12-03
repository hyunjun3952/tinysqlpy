import struct
from bisect import bisect_left, bisect_right
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from itertools import accumulate
from operator import itemgetter, sub

from .errors import malformed
from .pager import Pager, Parsed
from .record import encode_varint, read_varint, signed, varint_size
from .values import MAX_INT

INTERIOR, LEAF = 5, 13
MAX_DEPTH = 20
PARSED_BYTES = 1 << 20

type Entry = tuple[int, bytes]
type Change = tuple[int, bytes | None]


@dataclass
class Node:
    leaf: bool
    entries: list[Entry]


def page_start(number: int) -> int: return 100 if number == 1 else 0


def cells(node: Node) -> Iterator[bytes]:
    if node.leaf: return map(itemgetter(1), node.entries)
    return (child + encode_varint(key) for key, child in node.entries[:-1])


def used(node: Node) -> int:
    if node.leaf: return 8 + sum(map(len, cells(node))) + 2 * len(node.entries)
    return 12 + sum(6 + varint_size(key) for key, _ in node.entries[:-1])


def weight(node: Node, entry: Entry) -> int:
    return len(entry[1]) + 2 + (0 if node.leaf else varint_size(entry[0]))


def search(node: Node, rowid: int) -> int:
    return bisect_left(node.entries, rowid, hi=len(node.entries) - (not node.leaf), key=lambda entry: entry[0])


def visit(number: int, seen: set[int]) -> int:
    if number in seen: raise malformed()
    seen.add(number)
    return number


class BTree:
    def __init__(self, pager: Pager, root: int) -> None: self.pager, self.root = pager, root

    @classmethod
    def create(cls, pager: Pager) -> "BTree":
        tree = cls(pager, pager.allocate())
        tree.store(tree.root, Node(True, []))
        return tree

    def scan(self) -> Iterator[tuple[int, bytes]]: yield from self.walk(self.root, 0, set())

    def walk(self, number: int, depth: int, seen: set[int]) -> Iterator[tuple[int, bytes]]:
        node = self.load(visit(number, seen), MAX_INT, depth)
        for key, value in node.entries:
            if node.leaf: yield key, self.payload(value); continue
            yield from self.walk(int.from_bytes(value), depth + 1, seen)

    def find(self, rowid: int) -> bytes | None:
        node, depth = self.load(self.root, MAX_INT, 0), 0
        while not node.leaf: _, node = self.child(node, search(node, rowid), depth := depth + 1)
        if (index := search(node, rowid)) == len(node.entries) or node.entries[index][0] != rowid: return None
        return self.payload(node.entries[index][1])

    def last(self) -> int | None:
        number, depth = self.root, 0
        while not (parsed := self.parsed_page(number, depth))[0]: number, depth = int.from_bytes(parsed[2]), depth + 1
        return parsed[1][-1][0] if parsed[1] else None

    def put(self, rowid: int, payload: bytes) -> None: self.change_many({rowid: payload})

    def delete(self, rowid: int) -> None: self.change_many({rowid: None})

    def destroy(self) -> None:
        pages: set[int] = set()
        self.collect(self.root, 0, pages)
        for number in sorted(pages): self.pager.free(number)

    def collect(self, number: int, depth: int, pages: set[int]) -> None:
        node = self.load(visit(number, pages), MAX_INT, depth)
        for _, value in node.entries:
            if not node.leaf: self.collect(int.from_bytes(value), depth + 1, pages); continue
            for page, _ in self.overflow(value): visit(page, pages)

    def local_size(self, size: int) -> int:
        usable = self.pager.usable
        if size <= (largest := usable - 35): return size
        smallest = (usable - 12) * 32 // 255 - 23
        local = smallest + (size - smallest) % (usable - 4)
        return local if local <= largest else smallest

    def split_cell(self, cell: bytes) -> tuple[int, bytes, int]:
        size, offset = read_varint(cell, 0)
        _, offset = read_varint(cell, offset)
        local = cell[offset:offset + self.local_size(size)]
        return size, local, int.from_bytes(cell[offset + len(local):])

    def overflow(self, cell: bytes) -> Iterator[tuple[int, bytes]]:
        size, local, number = self.split_cell(cell)
        if size > self.pager.size * self.pager.page_size: raise malformed()
        remaining = size - len(local)
        while remaining > 0:
            page = self.pager.read(number)
            yield number, (chunk := page[4:4 + min(remaining, self.pager.usable - 4)])
            remaining -= len(chunk); number = int.from_bytes(page[:4])

    def payload(self, cell: bytes) -> bytes:
        size, local, _ = self.split_cell(cell)
        if size == len(local): return local
        return local + b"".join(chunk for _, chunk in self.overflow(cell))

    def free_overflow(self, cell: bytes) -> None:
        for number, _ in list(self.overflow(cell)): self.pager.free(number)

    def make_cell(self, rowid: int, payload: bytes) -> bytes:
        local = self.local_size(len(payload))
        cell = encode_varint(len(payload)) + encode_varint(rowid) + payload[:local]
        if local == len(payload): return cell
        following, step = 0, self.pager.usable - 4
        for start in reversed(range(local, len(payload), step)):
            number = self.pager.allocate()
            page = struct.pack(">I", following) + payload[start:start + step]
            self.pager.write(number, page.ljust(self.pager.page_size, b"\x00"))
            following = number
        return cell + struct.pack(">I", following)

    def parse_cell(self, page: bytes, offset: int, leaf: bool) -> Entry:
        if not leaf:
            key, end = read_varint(page, offset + 4)
            if end > self.pager.usable: raise malformed()
            return signed(key), page[offset:offset + 4]
        size, position = read_varint(page, offset)
        rowid, position = read_varint(page, position)
        local = self.local_size(size)
        if (end := position + local + (4 if size > local else 0)) > self.pager.usable: raise malformed()
        return signed(rowid), page[offset:end]

    def remember(self, key: tuple[bytes, int, int], parsed: Parsed) -> None:
        self.pager.parsed[key] = parsed
        while len(self.pager.parsed) > PARSED_BYTES // self.pager.page_size: self.pager.parsed.popitem(last=False)

    def parsed_page(self, number: int, depth: int) -> Parsed:
        if depth > MAX_DEPTH: raise malformed()
        page, start = self.pager.read(number), page_start(number)
        if (parsed := self.pager.parsed.get(key := (page, start, self.pager.usable))) is None:
            parsed = self.parse(page, start)
            if sum(len(value) for _, value in parsed[1]) <= self.pager.usable: self.remember(key, parsed)
        return parsed

    def load(self, number: int, bound: int, depth: int) -> Node:
        leaf, entries, right = self.parsed_page(number, depth)
        return Node(leaf, [*entries] if leaf else [*entries, (bound, right)])

    def parse(self, page: bytes, start: int) -> Parsed:
        if (kind := page[start]) not in (INTERIOR, LEAF): raise malformed()
        leaf = kind == LEAF
        pointers = start + (8 if leaf else 12)
        count = int.from_bytes(page[start + 3:start + 5])
        if (first := pointers + 2 * count) > self.pager.usable: raise malformed()
        offsets = struct.unpack_from(f">{count}H", page, pointers)
        if not all(first <= offset < self.pager.usable for offset in offsets): raise malformed()
        return leaf, tuple(self.parse_cell(page, offset, leaf) for offset in offsets), b"" if leaf else page[start + 8:start + 12]

    def fits(self, number: int, size: int) -> bool: return size <= self.pager.usable - page_start(number)

    def store(self, number: int, node: Node) -> None:
        if not self.append(number, node): self.rewrite(number, node)

    def grown(self, number: int, node: Node) -> tuple[Entry, ...] | None:
        start, page = page_start(number), self.pager.read(number)
        if not node.leaf or page[start] != LEAF: return None
        if (parsed := self.pager.parsed.get((page, start, self.pager.usable))) is None: return None
        old = parsed[1]
        if len(node.entries) != len(old) + 1 or tuple(node.entries[:-1]) != old: return None
        return old

    def append(self, number: int, node: Node) -> bool:
        if (old := self.grown(number, node)) is None: return False
        start, page, count = page_start(number), self.pager.read(number), len(old)
        cell = node.entries[-1][1]
        content = int.from_bytes(page[start + 5:start + 7]) or 65536
        if (top := content - len(cell)) < (pointers := start + 8) + 2 * (count + 1): return False
        grown = bytearray(page)
        grown[top:content] = cell
        struct.pack_into(">HH", grown, start + 3, count + 1, top % 65536)
        struct.pack_into(">H", grown, pointers + 2 * count, top)
        self.pager.write(number, stored := bytes(grown))
        self.remember((stored, start, self.pager.usable), (True, tuple(node.entries), b""))
        return True

    def split_tail(self, parent: Node, index: int, number: int, node: Node) -> bool:
        if not (old := self.grown(number, node)): return False
        fresh, bound = self.pager.allocate(), parent.entries[index][0]
        self.store(fresh, Node(True, node.entries[-1:]))
        parent.entries[index:index + 1] = [(old[-1][0], struct.pack(">I", number)), (bound, struct.pack(">I", fresh))]
        return True

    def rewrite(self, number: int, node: Node) -> None:
        start = page_start(number)
        page = bytearray(self.pager.page_size)
        page[:start] = self.pager.read(number)[:start]
        parts = list(cells(node))
        bounds = list(accumulate(map(len, parts), sub, initial=self.pager.usable))
        offsets, content = bounds[1:], bounds[-1]
        page[content:self.pager.usable] = b"".join(reversed(parts))
        struct.pack_into(">BHHHB", page, start, LEAF if node.leaf else INTERIOR, 0, len(offsets), content % 65536, 0)
        if not node.leaf: page[start + 8:start + 12] = node.entries[-1][1]
        struct.pack_into(f">{len(offsets)}H", page, pointers := start + (8 if node.leaf else 12), *offsets)
        self.pager.write(number, stored := bytes(page))
        if content < pointers + 2 * len(offsets): return
        right = b"" if node.leaf else node.entries[-1][1]
        self.remember((stored, start, self.pager.usable), (node.leaf, tuple(node.entries[:len(offsets)]), right))

    def split(self, node: Node) -> list[Node]:
        if used(node) <= self.pager.usable: return [node]
        sizes = list(accumulate(weight(node, entry) for entry in node.entries))
        middle = min(bisect_left(sizes, sizes[-1] // 2) + 1, len(sizes) - 1)
        return [*self.split(Node(node.leaf, node.entries[:middle])), *self.split(Node(node.leaf, node.entries[middle:]))]

    def spread(self, node: Node, numbers: list[int], bound: int) -> list[Entry]:
        parts = self.split(node)
        pages = numbers[:len(parts)] + [self.pager.allocate() for _ in parts[len(numbers):]]
        for number in numbers[len(parts):]: self.pager.free(number)
        for number, part in zip(pages, parts, strict=True): self.store(number, part)
        keys = [part.entries[-1][0] for part in parts[:-1]] + [bound]
        return [(key, struct.pack(">I", number)) for key, number in zip(keys, pages, strict=True)]

    def child(self, parent: Node, index: int, depth: int) -> tuple[int, Node]:
        key, value = parent.entries[index]
        return (number := int.from_bytes(value)), self.load(number, key, depth)

    def balance(self, parent: Node, index: int, node: Node, depth: int) -> bool:
        number = int.from_bytes(parent.entries[index][1])
        size, last = used(node), index == len(parent.entries) - 1
        small = size < self.pager.usable // 4 and not (last and node.leaf)
        underfull = small or len(node.entries) < (1 if node.leaf else 2)
        fits = self.fits(number, size)
        if fits and not underfull: return False
        if not fits and self.split_tail(parent, index, number, node): return True
        first, numbers = index, [number]
        if len(parent.entries) > 1:
            other = index - 1 if index else 1
            sibling_number, sibling = self.child(parent, other, depth)
            if sibling.leaf != node.leaf or sibling_number == number: raise malformed()
            left, right = (sibling, node) if other < index else (node, sibling)
            first, node = min(index, other), Node(node.leaf, left.entries + right.entries)
            numbers = [sibling_number, number] if other < index else [number, sibling_number]
        end = first + len(numbers)
        parent.entries[first:end] = self.spread(node, numbers, parent.entries[end - 1][0])
        return True

    def change(self, node: Node, items: list[Change], start: int, limit: int, depth: int) -> tuple[bool, int]:
        if not node.leaf:
            index = search(node, items[start][0])
            number, child = self.child(node, index, depth + 1)
            changed, end = self.change(child, items, start, min(limit, node.entries[index][0]), depth + 1)
            if not changed: return False, end
            if self.balance(node, index, child, depth + 1): return True, end
            self.store(number, child)
            return False, end
        end = bisect_right(items, limit, lo=start, key=itemgetter(0))
        for rowid, payload in items[start:end]:
            index = search(node, rowid)
            found = index < len(node.entries) and node.entries[index][0] == rowid
            if found: self.free_overflow(node.entries[index][1])
            node.entries[index:index + found] = [] if payload is None else [(rowid, self.make_cell(rowid, payload))]
        return True, end

    def change_many(self, changes: Mapping[int, bytes | None]) -> None:
        items, start = sorted(changes.items(), key=itemgetter(0)), 0
        while start < len(items):
            root = self.load(self.root, MAX_INT, 0)
            changed, start = self.change(root, items, start, MAX_INT, 0)
            if changed or len(root.entries) == 1: self.store_root(root)

    def split_root(self, node: Node) -> Node | None:
        if not (old := self.grown(self.root, node)): return None
        first, last = self.pager.allocate(), self.pager.allocate()
        self.store(first, Node(True, [*old])); self.store(last, Node(True, node.entries[-1:]))
        return Node(False, [(old[-1][0], struct.pack(">I", first)), (MAX_INT, struct.pack(">I", last))])

    def store_root(self, node: Node) -> None:
        if not node.leaf and len(node.entries) == 1:
            number = int.from_bytes(node.entries[0][1])
            if self.fits(self.root, used(child := self.load(number, MAX_INT, 1))):
                self.pager.free(number); self.store_root(child)
                return
        if self.fits(self.root, used(node)): self.store(self.root, node); return
        self.store_root(self.split_root(node) or Node(False, self.spread(node, [], MAX_INT)))
