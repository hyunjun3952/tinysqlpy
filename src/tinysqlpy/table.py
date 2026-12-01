from collections.abc import Iterator

from .evaluator import Record, column_affinity, find_collation, fold
from .nodes import BoundColumn, ColumnDef

ROWID_NAMES = {"rowid", "_rowid_", "oid"}


class Table:
    def __init__(self, name: str, columns: tuple[ColumnDef, ...]) -> None:
        self.name, self.columns = name, columns
        self.positions = {fold(column.name): position for position, column in enumerate(columns)}
        self.affinities = tuple(column_affinity(column.type_name) for column in columns)
        self.collations = tuple(find_collation(column.collation or "binary") for column in columns)
        self.rows: dict[int, Record] = {}

    def position(self, name: str) -> int | None: return self.positions.get(fold(name))

    def bound(self, position: int) -> BoundColumn:
        return BoundColumn(position + 1, self.affinities[position], self.collations[position])

    def insert(self, rows: list[Record]) -> None: self.rows.update(enumerate(rows, next(reversed(self.rows), 0) + 1))

    def scan(self) -> Iterator[tuple[int, Record]]: yield from self.rows.items()
