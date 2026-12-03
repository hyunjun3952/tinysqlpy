from collections.abc import Iterator
from dataclasses import dataclass

from .binder import children
from .evaluator import NUMERIC_AFFINITIES, apply_affinity, comparison_rules, convert, evaluate
from .index import Index
from .keywords import Keyword as K
from .nodes import Affinity, Binary, BoundColumn, Expr
from .record import decode_record
from .table import Table
from .tokens import TokenKind as T
from .values import Record, Value

type Bound = tuple[Expr, Affinity, bool]
type Match = tuple[Expr, Affinity, str]
type Limit = tuple[T, Expr, Affinity, str]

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


@dataclass
class HashJoin:
    position: int
    other: Expr
    rules: tuple[Affinity, str]

    def key(self, value: Value) -> Value: return convert(value, *self.rules)

    def build(self, inner: list[Record]) -> dict[Value, list[Record]]:
        buckets: dict[Value, list[Record]] = {}
        for row in inner:
            if (value := row[self.position]) is not None: buckets.setdefault(self.key(value), []).append(row)
        return buckets

    def probe(self, buckets: dict[Value, list[Record]], row: Record) -> list[Record]:
        value = evaluate(self.other, row)
        return [] if value is None else buckets.get(self.key(value), [])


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


def sides(condition: Expr | None, table: Table, offset: int) -> Iterator[tuple[Binary, T, BoundColumn, Expr]]:
    for node in conjuncts(condition):
        if not isinstance(node.op, T): continue
        for flipped, (column, other) in enumerate(((node.left, node.right), (node.right, node.left))):
            if not isinstance(column, BoundColumn) or not offset <= column.index <= offset + len(table.columns): continue
            if only_before(other, offset): yield node, FLIPPED.get(node.op, node.op) if flipped else node.op, column, other


def add_bounds(lookup: Lookup, limits: list[Limit], collation: str, affinity: Affinity) -> None:
    for op, other, rule_affinity, rule in limits:
        if rule != collation or not usable(rule_affinity, affinity): continue
        is_low, inclusive = RANGES[op]
        if is_low and lookup.low is None: lookup.low = other, rule_affinity, inclusive
        if not is_low and lookup.high is None: lookup.high = other, rule_affinity, inclusive


def lookup_for(index: Index, table: Table, found: dict[int, Match], bounds: dict[int, list[Limit]]) -> Lookup | None:
    order = index.tree.order
    keys: list[tuple[Expr, Affinity]] = []
    for position, collation in zip(index.positions, order.collations, strict=True):
        if (match := found.get(position)) is None or match[2] != collation: break
        keys.append((match[0], match[1]))
    lookup = Lookup(index, keys)
    if len(keys) < len(index.positions) and not order.descending[len(keys)]:
        position = index.positions[len(keys)]
        add_bounds(lookup, bounds.get(position, []), order.collations[len(keys)], table.affinities[position])
    if not keys and lookup.low is None and lookup.high is None: return None
    return lookup


def plan(condition: Expr | None, table: Table, offset: int) -> Lookup | RowidLookup | None:
    found: dict[int, Match] = {}
    bounds: dict[int, list[Limit]] = {}
    for node, op, column, other in sides(condition, table, offset):
        rowid = table.is_rowid(column.index - offset)
        if rowid and op is T.EQ: return RowidLookup(other)
        if rowid: continue
        affinity, collation = comparison_rules(column, other)
        if not usable(affinity, column.affinity): continue
        position = column.index - offset - 1
        if op is T.EQ: found.setdefault(position, (other, affinity, collation)); continue
        affinity, collation = comparison_rules(node.left, node.right)
        bounds.setdefault(position, []).append((op, other, affinity, collation))
    lookups = (lookup_for(index, table, found, bounds) for index in table.indexes)
    return max(filter(None, lookups), key=rank, default=None)


def rank(lookup: Lookup) -> tuple[int, int]: return len(lookup.keys), (lookup.low is not None) + (lookup.high is not None)


def hash_join(condition: Expr | None, table: Table, offset: int) -> HashJoin | None:
    for node, op, column, other in sides(condition, table, offset):
        if op is T.EQ: return HashJoin(column.index - offset, other, comparison_rules(node.left, node.right))
    return None
