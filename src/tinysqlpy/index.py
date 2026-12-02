from collections.abc import Iterable, Iterator, Sequence
from functools import total_ordering
from typing import Any

from .evaluator import collate, sort_key
from .pager import Pager
from .values import Record


@total_ordering
class Descending:
    def __init__(self, key: Any) -> None: self.key = key

    def __eq__(self, other: object) -> bool: return isinstance(other, Descending) and self.key == other.key

    def __lt__(self, other: "Descending") -> bool: return other.key < self.key


class Order:
    def __init__(self, collations: Sequence[str], descending: Sequence[bool]) -> None:
        self.collations, self.descending = tuple(collations), tuple(descending)

    def part(self, position: int, value: Any) -> Any:
        if position >= len(self.collations): return sort_key(value)
        key = sort_key(collate(value, self.collations[position]))
        return Descending(key) if self.descending[position] else key

    def key(self, values: Record) -> tuple[Any, ...]:
        return tuple(self.part(position, value) for position, value in enumerate(values))


class IndexTree:
    def __init__(self, pager: Pager, root: int, order: Order) -> None: self.pager, self.root, self.order = pager, root, order

    @classmethod
    def create(cls, pager: Pager, order: Order) -> "IndexTree": raise NotImplementedError

    def apply(self, removed: Iterable[bytes], added: Iterable[bytes]) -> None: raise NotImplementedError

    def scan(self) -> Iterator[bytes]: raise NotImplementedError

    def seek(self, prefix: Record) -> Iterator[bytes]: raise NotImplementedError

    def destroy(self) -> None: raise NotImplementedError
