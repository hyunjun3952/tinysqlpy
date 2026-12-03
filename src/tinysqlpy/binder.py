from dataclasses import dataclass, replace

from .aggregates import check_call, is_aggregate
from .errors import SQLError, misuse_of_aggregate, no_such, tree_too_large, unsupported_expression
from .evaluator import COMPARISONS, evaluate, find_collation, fold
from .keywords import Keyword as K
from .nodes import (
    Affinity,
    Between,
    Binary,
    BoundColumn,
    Call,
    Case,
    Cast,
    Collate,
    Column,
    Expr,
    In,
    Like,
    Literal,
    Param,
    Row,
    Unary,
)
from .table import ROWID, ROWID_NAMES, Table
from .tokens import QuoteKind
from .tokens import TokenKind as T

MAX_EXPR_DEPTH = 250


def comparable(op: K | T) -> bool: return op is K.IS or op in COMPARISONS


@dataclass
class Source:
    alias: str
    table: Table
    offset: int

    def bound(self, position: int) -> BoundColumn:
        bound = self.table.bound(position)
        return replace(bound, index=bound.index + self.offset)


class Scope:
    def __init__(self, table: Table | None = None) -> None:
        self.sources: list[Source] = []
        self.width = 0
        if table is not None: self.add(table)

    def add(self, table: Table, alias: str | None = None) -> None:
        self.sources.append(Source(fold(alias or table.name), table, self.width))
        self.width += len(table.columns) + 1

    def has(self, name: str) -> bool: return any(source.table.position(name) is not None for source in self.sources)

    def named(self, qualifier: list[str]) -> list[Source]:
        match qualifier:
            case []: return self.sources
            case [alias] | ["main", alias]: return [source for source in self.sources if source.alias == alias]
            case _: return []

    def find(self, qualifier: list[str], name: str) -> list[BoundColumn]:
        found: list[BoundColumn] = []
        for source in self.named(qualifier):
            if (position := source.table.position(name)) is not None: found.append(source.bound(position)); continue
            if name in ROWID_NAMES: found.append(source.bound(ROWID))
        return found

    def star(self, qualifier: str | None) -> list[BoundColumn]:
        sources = self.sources if qualifier is None else [source for source in self.sources if source.alias == fold(qualifier)]
        if qualifier is not None and not sources: raise no_such("table", qualifier)
        return [source.bound(position) for source in sources for position in range(len(source.table.columns))]


def truth_name(node: Expr, scope: Scope | None) -> str | None:
    if not isinstance(node, Column) or node.quote is not None or len(node.parts) != 1: return None
    if (name := fold(node.parts[0])) not in ("true", "false"): return None
    if scope is not None and scope.has(name): return None
    return name


def resolve(column: Column, scope: Scope | None, aliases: dict[str, Expr]) -> Expr:
    *qualifier, name = [fold(part) for part in column.parts]
    full = ".".join(column.parts)
    if scope is not None and (found := scope.find(qualifier, name)):
        if len(found) > 1: raise SQLError(f"ambiguous column name: {full}")
        return found[0]
    if qualifier: raise no_such("column", full)
    if alias := aliases.get(name): return alias
    if column.quote is QuoteKind.DOUBLE: return Literal(column.parts[0])
    if word := truth_name(column, scope): return Literal(int(word == "true"))
    raise no_such("column", full)


def children(node: Expr) -> tuple[Expr, ...]:
    match node:
        case Unary(_, operand) | Collate(operand): return (operand,)
        case Binary(_, left, right): return (left, right)
        case Between(operand, low, high): return (operand, low, high)
        case In(operand, items): return (operand, *items)
        case Like(_, operand, pattern, escape): return (operand, pattern) if escape is None else (operand, pattern, escape)
        case Call(_, args): return args
        case Cast(operand): return (operand,)
        case Row(items): return items
        case Case(base, whens, other):
            parts = [part for pair in whens for part in pair]
            return (*filter(None, (base,)), *parts, *filter(None, (other,)))
        case Literal() | Param() | Column() | BoundColumn(): return ()
        case _: raise unsupported_expression(type(node).__name__)


def find_call(node: Expr) -> Call | None:
    if isinstance(node, Call) and is_aggregate(node): return node
    return next(filter(None, map(find_call, children(node))), None)


def is_constant(node: Expr) -> bool:
    match node:
        case Literal(): return True
        case Param(): return False
        case Column(): return truth_name(node, None) is not None
    if parts := children(node): return all(map(is_constant, parts))
    raise unsupported_expression(type(node).__name__)


def column_positions(node: Expr) -> set[int]:
    if isinstance(node, BoundColumn): return {node.index - 1}
    return {position for part in children(node) for position in column_positions(part)}


def require_runnable(node: Expr) -> None:
    match node:
        case Literal(): evaluate(node)
        case Binary(op): evaluate(Binary(op, Literal(0), Literal(0)))
        case Like(op, escape=escape):
            if escape is not None and column_positions(escape): escape = Literal(" ")
            evaluate(Like(op, Literal(None), Literal(None), escape))
        case _: pass
    for part in children(node): require_runnable(part)


def is_qualified(node: Expr) -> bool:
    if isinstance(node, Column): return len(node.parts) > 1
    return any(map(is_qualified, children(node)))


def require_shallow(node: Expr) -> None:
    level = (node,)
    for _ in range(MAX_EXPR_DEPTH):
        if not (level := tuple(part for parent in level for part in children(parent))): return
    raise tree_too_large()


def bind(
    node: Expr, scope: Scope | Table | None, aliases: dict[str, Expr] | None = None, calls: bool = False, aggregated: bool = False
) -> Expr:
    if isinstance(node, Literal): return node
    require_shallow(node)
    bound = bind_tree(node, Scope(scope) if isinstance(scope, Table) else scope, aliases or {})
    if not calls and (call := find_call(bound)): raise misuse_of_aggregate(call.name, aggregated)
    return bound


def lift(node: Expr, calls: list[Call], keys: list[Expr], width: int) -> Expr:
    def child(part: Expr) -> Expr: return lift(part, calls, keys, width)
    def optional(part: Expr | None) -> Expr | None: return None if part is None else child(part)
    match node:
        case _ if node in keys: return BoundColumn(width + keys.index(node), Affinity.BLOB)
        case Call() if is_aggregate(node):
            if inner := next(filter(None, map(find_call, node.args)), None): raise misuse_of_aggregate(inner.name)
            if node not in calls: calls.append(node)
            return BoundColumn(width + len(keys) + calls.index(node), Affinity.BLOB)
        case Call(name, args, star): return Call(name, tuple(map(child, args)), star)
        case Cast(operand, type_name): return Cast(child(operand), type_name)
        case Case(base, whens, other):
            return Case(optional(base), tuple((child(when), child(then)) for when, then in whens), optional(other))
        case Literal() | BoundColumn(): return node
        case Unary(op, operand): return Unary(op, child(operand))
        case Binary(op, left, right): return Binary(op, child(left), child(right))
        case Collate(operand, name): return Collate(child(operand), name)
        case Between(operand, low, high): return Between(child(operand), child(low), child(high))
        case In(operand, items): return In(child(operand), tuple(map(child, items)))
        case Like(op, operand, pattern, escape):
            return Like(op, child(operand), child(pattern), None if escape is None else child(escape))
    raise unsupported_expression(type(node).__name__)


def bind_tree(node: Expr, scope: Scope | None, aliases: dict[str, Expr]) -> Expr:
    def child(part: Expr) -> Expr: return bind_tree(part, scope, aliases)
    def optional(part: Expr | None) -> Expr | None: return None if part is None else child(part)
    match node:
        case Literal(): return node
        case Column(): return resolve(node, scope, aliases)
        case Unary(op, operand): return Unary(op, child(operand))
        case Binary(op, Row(left_items) as left, Row(right_items)) if comparable(op) and len(left_items) == len(right_items):
            raise unsupported_expression(type(left).__name__)
        case In(Row(items) as operand, rows) if all(isinstance(row, Row) and len(row.items) == len(items) for row in rows):
            raise unsupported_expression(type(operand).__name__)
        case Row(): raise SQLError("row value misused")
        case Binary(K.IS, left, right) if (word := truth_name(right, scope)) and word not in aliases:
            return Binary(K.IS, Unary(K.NOT, Unary(K.NOT, child(left))), Literal(int(word == "true")))
        case Binary(op, left, right): return Binary(op, child(left), child(right))
        case Collate(operand, name): return Collate(child(operand), find_collation(name))
        case Call(name, args, star): return check_call(Call(name, tuple(map(child, args)), star))
        case Cast(operand, type_name): return Cast(child(operand), type_name)
        case Case(base, whens, other):
            return Case(optional(base), tuple((child(when), child(then)) for when, then in whens), optional(other))
        case Between(operand, low, high): return Between(child(operand), child(low), child(high))
        case In(operand, items): return In(child(operand), tuple(map(child, items)))
        case Like(op, operand, pattern, escape):
            return Like(op, child(operand), child(pattern), None if escape is None else child(escape))
    raise unsupported_expression(type(node).__name__)
