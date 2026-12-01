from collections.abc import Iterable, Iterator

from .btree import BTree
from .errors import malformed
from .evaluator import apply_affinity, column_affinity, evaluate, find_collation, fold
from .nodes import Affinity, BoundColumn, ColumnDef, Expr
from .record import decode_record, encode_record
from .values import Record

ROWID_NAMES = {"rowid", "_rowid_", "oid"}
ROWID = -1


class Table:
    def __init__(self, name: str, columns: tuple[ColumnDef, ...], tree: BTree) -> None:
        self.name, self.columns, self.tree = name, columns, tree
        self.positions = {fold(column.name): position for position, column in enumerate(columns)}
        self.affinities = tuple(column_affinity(column.type_name) for column in columns)
        self.collations = tuple(find_collation(column.collation or "binary") for column in columns)
        self.rowid_column = next((
            position for position, column in enumerate(columns)
            if column.primary_key and (column.type_name or "").strip("\"'`[]").upper() == "INTEGER"
        ), None)
        self.stored = tuple(
            position for position, column in enumerate(columns) if column.generated is None or column.stored
        )
        self.defaults: Record = (None,) * len(columns)
        self.generated: list[tuple[int, Expr]] = []
        self.checks: list[tuple[str, Expr]] = []
        self.read_only = False

    def position(self, name: str) -> int | None: return self.positions.get(fold(name))

    def bound(self, position: int) -> BoundColumn:
        if position == ROWID: return BoundColumn(0, Affinity.INTEGER)
        return BoundColumn(position + 1, self.affinities[position], self.collations[position])

    def encode(self, values: Record) -> bytes:
        return encode_record(tuple(None if position == self.rowid_column else values[position] for position in self.stored))

    def decode(self, rowid: int, payload: bytes) -> Record:
        if len(record := decode_record(payload)) > len(self.stored): raise malformed()
        values = list(self.defaults)
        for position, value in zip(self.stored, record, strict=False):
            real = isinstance(value, int) and self.affinities[position] is Affinity.REAL
            values[position] = float(value) if real else value
        if self.rowid_column is not None: values[self.rowid_column] = rowid
        for position, expr in self.generated:
            if position in self.stored: continue
            values[position] = apply_affinity(evaluate(expr, (rowid, *values)), self.affinities[position])
        return tuple(values)

    def insert(self, rows: dict[int, Record]) -> None:
        for rowid, values in rows.items(): self.tree.put(rowid, self.encode(values))

    def delete(self, rowids: Iterable[int]) -> None:
        for rowid in rowids: self.tree.delete(rowid)

    def scan(self) -> Iterator[tuple[int, Record]]:
        for rowid, payload in self.tree.scan(): yield rowid, self.decode(rowid, payload)
