from collections.abc import Iterator
from dataclasses import dataclass

from .binder import children
from .evaluator import NUMERIC_AFFINITIES, apply_affinity, comparison_rules, evaluate
from .index import Index
from .keywords import Keyword as K
from .nodes import Affinity, Binary, BoundColumn, Expr
from .record import decode_record
from .table import Table
from .tokens import TokenKind as T
from .values import Record


@dataclass
class Lookup:
    index: Index
    keys: list[tuple[Expr, Affinity]]

    def rows(self, table: Table, row: Record) -> list[tuple[int, Record]]:
        keys = tuple(apply_affinity(evaluate(expr, row), affinity) for expr, affinity in self.keys)
        if None in keys: return []
        rowids = [decode_record(payload)[-1] for payload in self.index.tree.seek(keys)]
        return [found for rowid in rowids if isinstance(rowid, int) for found in table.scan(rowid)]


@dataclass
class RowidLookup:
    expr: Expr

    def rows(self, table: Table, row: Record) -> list[tuple[int, Record]]:
        key = apply_affinity(evaluate(self.expr, row), Affinity.NUMERIC)
        if not isinstance(key, int) or not -(2 ** 63) <= key < 2 ** 63: return []
        return list(table.scan(key))


def conjuncts(node: Expr | None) -> Iterator[Binary]:
    match node:
        case Binary(K.AND, left, right): yield from conjuncts(left); yield from conjuncts(right)
        case Binary(T.EQ): yield node
        case _: return


def only_before(node: Expr, limit: int) -> bool:
    if isinstance(node, BoundColumn): return node.index < limit
    return all(only_before(part, limit) for part in children(node))


def comparison_class(affinity: Affinity) -> Affinity: return Affinity.NUMERIC if affinity in NUMERIC_AFFINITIES else affinity


def plan(condition: Expr | None, table: Table, offset: int) -> Lookup | RowidLookup | None:
    found: dict[int, tuple[Expr, Affinity, str]] = {}
    for node in conjuncts(condition):
        for column, other in ((node.left, node.right), (node.right, node.left)):
            if not isinstance(column, BoundColumn) or not offset <= column.index <= offset + len(table.columns): continue
            if not only_before(other, offset): continue
            if table.is_rowid(column.index - offset): return RowidLookup(other)
            affinity, collation = comparison_rules(column, other)
            if affinity is not comparison_class(column.affinity): continue
            found.setdefault(column.index - offset - 1, (other, affinity, collation))
    best: Lookup | None = None
    for index in table.indexes:
        keys: list[tuple[Expr, Affinity]] = []
        for position, collation in zip(index.positions, index.tree.order.collations, strict=True):
            if (match := found.get(position)) is None or match[2] != collation: break
            keys.append((match[0], match[1]))
        if keys and (best is None or len(keys) > len(best.keys)): best = Lookup(index, keys)
    return best
