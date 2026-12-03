from collections.abc import Iterable, Iterator

from .btree import BTree
from .errors import malformed
from .evaluator import apply_affinity, column_affinity, evaluate, find_collation, fold
from .index import Index
from .nodes import Affinity, BoundColumn, ColumnDef, Expr
from .record import decode_record, encode_record
from .values import Record

ROWID_NAMES = {"rowid", "_rowid_", "oid"}
ROWID = -1


class Table:
    def __init__(
        self, name: str, columns: tuple[ColumnDef, ...], tree: BTree,
        primary_key: tuple[int, ...] = (), keys: tuple[tuple[int, ...], ...] = (), primary_slot: int = 0,
    ) -> None:
        self.name, self.columns, self.tree = name, columns, tree
        self.positions = {fold(column.name): position for position, column in enumerate(columns)}
        self.affinities = tuple(column_affinity(column.type_name) for column in columns)
        self.collations = tuple(find_collation(column.collation or "binary") for column in columns)
        self.primary_key = primary_key or tuple(position for position, column in enumerate(columns) if column.primary_key)
        self.rowid_column = (
            self.primary_key[0]
            if len(self.primary_key) == 1 and (columns[self.primary_key[0]].type_name or "").strip("\"'`[]").upper() == "INTEGER"
            else None
        )
        self.rowid_label = f"{name}.{'rowid' if self.rowid_column is None else columns[self.rowid_column].name}"
        alias = (self.rowid_column,)
        candidates = [
            (position,) for position, column in enumerate(columns)
            if column.unique or (column.primary_key and position != self.rowid_column)
        ]
        table_keys = list(keys)
        if primary_key and primary_key != alias: table_keys.insert(primary_slot, primary_key)
        self.unique_keys = tuple(dict.fromkeys(candidates + table_keys))
        self.stored = tuple(
            position for position, column in enumerate(columns) if column.generated is None or column.stored
        )
        self.defaults: Record = (None,) * len(columns)
        self.generated: list[tuple[int, Expr]] = []
        self.checks: list[tuple[str, Expr]] = []
        self.read_only = False
        self.indexes: list[Index] = []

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
        self.tree.change_many({rowid: self.encode(values) for rowid, values in rows.items()})

    def delete(self, rowids: Iterable[int]) -> None: self.tree.change_many(dict.fromkeys(rowids))

    def is_rowid(self, index: int) -> bool: return index == 0 or index - 1 == self.rowid_column

    def __contains__(self, rowid: int) -> bool: return self.tree.find(rowid) is not None

    def last_rowid(self) -> int | None: return self.tree.last()

    def scan(self, key: int | None = None) -> Iterator[tuple[int, Record]]:
        if key is None:
            for rowid, payload in self.tree.scan(): yield rowid, self.decode(rowid, payload)
            return
        if (payload := self.tree.find(key)) is not None: yield key, self.decode(key, payload)
