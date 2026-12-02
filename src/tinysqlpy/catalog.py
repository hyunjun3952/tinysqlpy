from collections.abc import Callable
from graphlib import CycleError, TopologicalSorter

from .binder import bind, column_positions, is_constant, is_qualified, require_runnable, require_shallow
from .btree import BTree
from .errors import SQLError, malformed
from .evaluator import apply_affinity, evaluate, find_collation, fold
from .index import Index, IndexTree, Order
from .lexer import Lexer
from .nodes import ColumnDef, CreateIndex, CreateTable, Expr, Literal
from .record import decode_record
from .table import ROWID, Table
from .tokens import TokenKind as T
from .values import Record, Value

MAX_COLUMNS = 2000
AUTO_INDEX = "sqlite_autoindex_"


def check_column(column: ColumnDef) -> None:
    if key := next((key for key in column.references if len(key.columns) > 1), None):
        raise SQLError(f"foreign key on {column.name} should reference only one column of table {key.table}")
    if column.generated is not None:
        if column.default is not None: raise SQLError("cannot use DEFAULT on a generated column")
        if column.primary_key: raise SQLError("generated columns cannot be part of the PRIMARY KEY")
    if column.default is None: return
    require_shallow(column.default)
    if not is_constant(column.default): raise SQLError(f"default value of column [{column.name}] is not constant")


def generation_order(table: Table) -> list[tuple[int, Expr]]:
    exprs = {
        position: bind(column.generated, table)
        for position, column in enumerate(table.columns) if column.generated is not None
    }
    graph: dict[int, list[int]] = {}
    for position, expr in exprs.items():
        if ROWID in (used := column_positions(expr)): raise SQLError("no such column: rowid")
        graph[position] = [other for other in used if other in exprs]
    try: return [(position, exprs[position]) for position in TopologicalSorter(graph).static_order()]
    except CycleError as error:
        raise SQLError(f'generated column loop on "{table.columns[error.args[1][0]].name}"') from None


def default_row(table: Table) -> Record:
    return tuple(
        apply_affinity(evaluate(bind(column.default or Literal(None), None)), affinity)
        for column, affinity in zip(table.columns, table.affinities, strict=True)
    )


def schema_sql(sql: str, statement: CreateTable) -> str:
    tokens = Lexer(sql).tokenize()
    first = tokens[5 if statement.if_not_exists else 2]
    last = tokens[-3] if tokens[-2].kind is T.SEMICOLON else tokens[-2]
    return f"CREATE TABLE {sql[first.start:last.end]}"


def index_sql(sql: str, statement: CreateIndex) -> str:
    tokens = Lexer(sql).tokenize()
    first = tokens[(5 if statement.if_not_exists else 2) + statement.unique]
    last = tokens[-3] if tokens[-2].kind is T.SEMICOLON else tokens[-2]
    return f"CREATE {'UNIQUE ' if statement.unique else ''}INDEX {sql[first.start:last.end]}"


def build_index(statement: CreateIndex, table: Table, open_tree: Callable[[Order], IndexTree]) -> Index:
    positions: list[int] = []
    collations: list[str] = []
    for column in statement.columns:
        if (position := table.position(column.name)) is None:
            raise SQLError(f"no such column: {column.name}")
        positions.append(position)
        collations.append(table.collations[position] if column.collation is None else find_collation(column.collation))
    tree = open_tree(Order(collations, [column.descending for column in statement.columns]))
    label = ", ".join(f"{table.name}.{table.columns[position].name}" for position in positions)
    return Index(statement.name, label, tuple(positions), tree, statement.unique)


def auto_index(table: Table, number: int, open_tree: Callable[[Order], IndexTree]) -> Index:
    position = table.unique_positions[number - 1]
    tree = open_tree(Order([table.collations[position]], [False]))
    label = f"{table.name}.{table.columns[position].name}"
    return Index(f"{AUTO_INDEX}{table.name}_{number}", label, (position,), tree, True)


def schema_row(payload: bytes) -> tuple[str, str, str, Value, Value]:
    match decode_record(payload):
        case (str(kind), str(name), str(owner), root, sql): return kind, name, owner, root, sql
        case _: raise malformed()


def build_table(statement: CreateTable, tree: BTree) -> Table:
    if len(statement.columns) > MAX_COLUMNS: raise SQLError(f"too many columns on {statement.name}")
    seen: set[str] = set()
    for column in statement.columns:
        if (name := fold(column.name)) in seen: raise SQLError(f"duplicate column name: {column.name}")
        seen.add(name); check_column(column)
    if sum(column.primary_key for column in statement.columns) > 1:
        raise SQLError(f'table "{statement.name}" has more than one primary key')
    if all(column.generated is not None for column in statement.columns):
        raise SQLError("must have at least one non-generated column")
    table = Table(statement.name, statement.columns, tree)
    table.defaults = default_row(table)
    table.generated = generation_order(table)
    table.checks = [(check.label, bind(check.expr, table)) for column in statement.columns for check in column.checks]
    return table


def require_supported(statement: CreateTable, table: Table) -> None:
    if any(column.generated is not None and is_qualified(column.generated) for column in statement.columns):
        raise SQLError('the "." operator prohibited in generated columns')
    for _, expr in [*table.checks, *table.generated]: require_runnable(expr)
