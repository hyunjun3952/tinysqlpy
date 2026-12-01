from collections.abc import Iterable, Iterator

from .evaluator import Record, column_affinity, find_collation, fold
from .nodes import BoundColumn, ColumnDef, Expr

ROWID_NAMES = {"rowid", "_rowid_", "oid"}


class Table:
    def __init__(self, name: str, columns: tuple[ColumnDef, ...]) -> None:
        self.name, self.columns = name, columns
        self.positions = {fold(column.name): position for position, column in enumerate(columns)}
        self.affinities = tuple(column_affinity(column.type_name) for column in columns)
        self.collations = tuple(find_collation(column.collation or "binary") for column in columns)
        self.rowid_column = next((
            position for position, column in enumerate(columns)
            if column.primary_key and (column.type_name or "").upper() == "INTEGER"
        ), None)
        self.generated: list[tuple[int, Expr]] = []
        self.checks: list[tuple[str, Expr]] = []
        self.rows: dict[int, Record] = {}

    def position(self, name: str) -> int | None: return self.positions.get(fold(name))

    def bound(self, position: int) -> BoundColumn:
        return BoundColumn(position + 1, self.affinities[position], self.collations[position])

    def insert(self, rows: dict[int, Record]) -> None: self.rows.update(rows)

    def delete(self, rowids: Iterable[int]) -> None:
        for rowid in rowids: del self.rows[rowid]

    def scan(self) -> Iterator[tuple[int, Record]]: yield from sorted(self.rows.items())
