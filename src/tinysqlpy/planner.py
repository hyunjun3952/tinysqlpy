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
from .values import Record, Value

type Bound = tuple[Expr, Affinity, bool]

RANGES = {T.LT: (False, False), T.LTE: (False, True), T.GT: (True, False), T.GTE: (True, True)}
FLIPPED = {T.LT: T.GT, T.LTE: T.GTE, T.GT: T.LT, T.GTE: T.LTE}


@dataclass
class Lookup:
    index: Index
    keys: list[tuple[Expr, Affinity]]
    low: Bound | None = None
    high: Bound | None = None

    def bound(self, bound: Bound | None, row: Record) -> tuple[Value, bool] | None:
        if bound is None: return None
        return apply_affinity(evaluate(bound[0], row), bound[1]), bound[2]

    def rows(self, table: Table, row: Record) -> list[tuple[int, Record]]:
        keys = tuple(apply_affinity(evaluate(expr, row), affinity) for expr, affinity in self.keys)
        low, high = self.bound(self.low, row), self.bound(self.high, row)
        if None in keys or (low is not None and low[0] is None) or (high is not None and high[0] is None): return []
        found = self.index.tree.seek(keys) if low is None and high is None else self.index.tree.span(keys, low, high)
        rowids = [decode_record(payload)[-1] for payload in found]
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
        case Binary(T.EQ | T.LT | T.LTE | T.GT | T.GTE): yield node
        case _: return


def only_before(node: Expr, limit: int) -> bool:
    if isinstance(node, BoundColumn): return node.index < limit
    return all(only_before(part, limit) for part in children(node))


def comparison_class(affinity: Affinity) -> Affinity: return Affinity.NUMERIC if affinity in NUMERIC_AFFINITIES else affinity


def usable(affinity: Affinity, column: Affinity) -> bool: return affinity is Affinity.BLOB or affinity is comparison_class(column)


def plan(condition: Expr | None, table: Table, offset: int) -> Lookup | RowidLookup | None:
    found: dict[int, tuple[Expr, Affinity, str]] = {}
    bounds: dict[int, list[tuple[T, Expr, Affinity, str]]] = {}
    for node in conjuncts(condition):
        for flipped, (column, other) in enumerate(((node.left, node.right), (node.right, node.left))):
            if not isinstance(column, BoundColumn) or not offset <= column.index <= offset + len(table.columns): continue
            if not only_before(other, offset): continue
            if node.op is T.EQ and table.is_rowid(column.index - offset): return RowidLookup(other)
            if table.is_rowid(column.index - offset): continue
            affinity, collation = comparison_rules(column, other)
            if not usable(affinity, column.affinity): continue
            position = column.index - offset - 1
            if node.op is T.EQ: found.setdefault(position, (other, affinity, collation)); continue
            if not isinstance(node.op, T): continue
            affinity, collation = comparison_rules(node.left, node.right)
            bounds.setdefault(position, []).append((FLIPPED[node.op] if flipped else node.op, other, affinity, collation))
    best: Lookup | None = None
    for index in table.indexes:
        order = index.tree.order
        keys: list[tuple[Expr, Affinity]] = []
        for position, collation in zip(index.positions, order.collations, strict=True):
            if (match := found.get(position)) is None or match[2] != collation: break
            keys.append((match[0], match[1]))
        lookup = Lookup(index, keys)
        if len(keys) < len(index.positions) and not order.descending[len(keys)]:
            position, collation = index.positions[len(keys)], order.collations[len(keys)]
            for op, other, affinity, rule in bounds.get(position, []):
                if rule != collation or not usable(affinity, table.affinities[position]): continue
                if RANGES[op][0] and lookup.low is None: lookup.low = other, affinity, RANGES[op][1]
                if not RANGES[op][0] and lookup.high is None: lookup.high = other, affinity, RANGES[op][1]
        if not keys and lookup.low is None and lookup.high is None: continue
        if best is None or rank(lookup) > rank(best): best = lookup
    return best


def rank(lookup: Lookup) -> tuple[int, int]: return len(lookup.keys), (lookup.low is not None) + (lookup.high is not None)
