from .aggregates import check_call, misuse
from .errors import SQLError
from .evaluator import evaluate, find_collation, fold
from .keywords import Keyword as K
from .nodes import Affinity, Between, Binary, BoundColumn, Call, Collate, Column, Expr, In, Like, Literal, Param, Unary
from .table import ROWID, ROWID_NAMES, Table
from .tokens import QuoteKind

MAX_EXPR_DEPTH = 250


def unsupported(node: Expr) -> SQLError: return SQLError(f"unsupported expression: {type(node).__name__}")


def truth_name(node: Expr, table: Table | None) -> str | None:
    if not isinstance(node, Column) or node.quote is not None or len(node.parts) != 1: return None
    if (name := fold(node.parts[0])) not in ("true", "false"): return None
    if table is not None and table.position(name) is not None: return None
    return name


def resolve(column: Column, table: Table | None, aliases: dict[str, Expr]) -> Expr:
    *qualifier, name = [fold(part) for part in column.parts]
    if table is not None and qualifier in([], [fold(table.name)], ["main", fold(table.name)]):
        if (position := table.position(name)) is not None: return table.bound(position)
        if name in ROWID_NAMES: return table.bound(ROWID)
    if not qualifier:
        if alias := aliases.get(name): return alias
        if column.quote is QuoteKind.DOUBLE: return Literal(column.parts[0])
        if word := truth_name(column, table): return Literal(int(word == "true"))
    raise SQLError(f"no such column: {'.'.join(column.parts)}")


def children(node: Expr) -> tuple[Expr, ...]:
    match node:
        case Unary(_, operand) | Collate(operand): return (operand,)
        case Binary(_, left, right): return (left, right)
        case Between(operand, low, high): return (operand, low, high)
        case In(operand, items): return (operand, *items)
        case Like(_, operand, pattern, escape): return (operand, pattern) if escape is None else (operand, pattern, escape)
        case Call(_, args): return args
        case Literal() | Param() | Column() | BoundColumn(): return ()
        case _: raise unsupported(node)


def find_call(node: Expr) -> Call | None:
    if isinstance(node, Call): return node
    return next(filter(None, map(find_call, children(node))), None)


def is_constant(node: Expr) -> bool:
    match node:
        case Literal(): return True
        case Param(): return False
        case Column(): return truth_name(node, None) is not None
        case _:
            if parts := children(node): return all(map(is_constant, parts))
    raise unsupported(node)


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
    raise SQLError("expression tree is too large")


def bind(node: Expr, table: Table | None, aliases: dict[str, Expr] | None = None, calls: bool = False) -> Expr:
    require_shallow(node)
    bound = bind_tree(node, table, aliases or {})
    if not calls and (call := find_call(bound)): raise misuse(call)
    return bound


def lift(node: Expr, calls: list[Call], width: int) -> Expr:
    def child(part: Expr) -> Expr: return lift(part, calls, width)
    match node:
        case Call():
            if inner := next(filter(None, map(find_call, node.args)), None): raise misuse(inner)
            if node not in calls: calls.append(node)
            return BoundColumn(width + calls.index(node), Affinity.BLOB)
        case Literal() | BoundColumn(): return node
        case Unary(op, operand): return Unary(op, child(operand))
        case Binary(op, left, right): return Binary(op, child(left), child(right))
        case Collate(operand, name): return Collate(child(operand), name)
        case Between(operand, low, high): return Between(child(operand), child(low), child(high))
        case In(operand, items): return In(child(operand), tuple(map(child, items)))
        case Like(op, operand, pattern, escape):
            return Like(op, child(operand), child(pattern), None if escape is None else child(escape))
    raise unsupported(node)


def bind_tree(node: Expr, table: Table | None, aliases: dict[str, Expr]) -> Expr:
    def child(part: Expr) -> Expr: return bind_tree(part, table, aliases)
    match node:
        case Literal(): return node
        case Column(): return resolve(node, table, aliases)
        case Unary(op, operand): return Unary(op, child(operand))
        case Binary(K.IS, left, right) if (word := truth_name(right, table)) and word not in aliases:
            return Binary(K.IS, Unary(K.NOT, Unary(K.NOT, child(left))), Literal(int(word == "true")))
        case Binary(op, left, right): return Binary(op, child(left), child(right))
        case Collate(operand, name): return Collate(child(operand), find_collation(name))
        case Call(name, args, star): return check_call(Call(name, tuple(map(child, args)), star))
        case Between(operand, low, high): return Between(child(operand), child(low), child(high))
        case In(operand, items): return In(child(operand), tuple(map(child, items)))
        case Like(op, operand, pattern, escape):
            return Like(op, child(operand), child(pattern), None if escape is None else child(escape))
    raise unsupported(node)
